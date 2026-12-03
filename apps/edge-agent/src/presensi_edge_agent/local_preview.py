from __future__ import annotations

import hmac
import json
import logging
import math
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal, cast
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

import httpx

from presensi_edge_agent.config import EdgeConfig, PreviewSettings


@dataclass(slots=True)
class _CalibrationAggregate:
    sample_count: int = 0
    top1_min: float | None = None
    top1_sum: float = 0.0
    top1_max: float | None = None
    margin_min: float | None = None
    margin_sum: float = 0.0
    margin_max: float | None = None
    identity_match_count: int = 0

    def add(
        self,
        *,
        top1_similarity: float,
        top1_top2_margin: float,
        expected_identity_match: bool | None,
    ) -> None:
        self.sample_count += 1
        self.top1_min = (
            top1_similarity
            if self.top1_min is None
            else min(self.top1_min, top1_similarity)
        )
        self.top1_sum += top1_similarity
        self.top1_max = (
            top1_similarity
            if self.top1_max is None
            else max(self.top1_max, top1_similarity)
        )
        self.margin_min = (
            top1_top2_margin
            if self.margin_min is None
            else min(self.margin_min, top1_top2_margin)
        )
        self.margin_sum += top1_top2_margin
        self.margin_max = (
            top1_top2_margin
            if self.margin_max is None
            else max(self.margin_max, top1_top2_margin)
        )
        if expected_identity_match is True:
            self.identity_match_count += 1


_PREVIEW_SESSION_TTL_SECONDS = 300.0
_CAMERA_TEST_SESSION_PATH = "/v1/session?purpose=camera-preview"
_IDENTITY_SESSION_PATH = "/v1/session?purpose=identity-preview"
_IDENTITY_SESSION_TTL_SECONDS = 45.0
_PREVIEW_FRAME_MAX_AGE_SECONDS = 3.0
_PREVIEW_FRAME_SEQUENCE_HEADER = "X-Presensi-Frame-Sequence"


class LocalCameraPreview:
    """Loopback-only, operator-authorized view of the agent's existing camera feed."""

    def __init__(
        self,
        config: EdgeConfig,
        settings: PreviewSettings | None = None,
        *,
        identity_authorizer: Callable[[str], bool] | None = None,
    ) -> None:
        self.config = config
        self.settings = settings or config.preview
        self._lock = threading.RLock()
        self._frame_condition = threading.Condition(self._lock)
        self._jpeg_frame: bytes | None = None
        self._last_frame_at = 0.0
        self._jpeg_sequence = 0
        self._frames_invalid_before = 0.0
        self._status: dict[str, object] = {
            "camera_open": False,
            "session_active": False,
            "recognition_state": "starting",
            "recognition_reason_code": None,
            "display_name": None,
            "diagnostic_candidate": None,
            "attendance_result": None,
            "camera_observation": {
                "state": "pending",
                "message": "Menunggu pemeriksaan frame kamera.",
                "frame_width": 0,
                "frame_height": 0,
                "face_count": 0,
                "faces": [],
            },
            "camera_metrics": {
                "frame_width": None,
                "frame_height": None,
                "capture_fps": None,
                "requested_fps": float(config.camera.fps),
                "driver_fps": None,
                "quality_state": "not_checked",
                "quality_source": None,
                "quality_checked_at": None,
                "measured_at": datetime.now(UTC).isoformat(),
            },
            "updated_at": None,
        }
        self._observation_at: float | None = None
        self._attendance_result_at: float | None = None
        self._sessions: dict[str, float] = {}
        self._camera_test_tokens: set[str] = set()
        self._identity_authorizer = identity_authorizer
        # Credentials live only in RAM for the non-renewable operator lease.
        self._identity_sessions: dict[str, tuple[float, str]] = {}
        self._identity_candidate: dict[str, object] | None = None
        self._identity_state = "waiting"
        self._identity_candidate_at = 0.0
        self._attendance_epoch = 0
        self._last_kiosk_hint_at = 0.0
        self._last_kiosk_stream_at = 0.0
        self._calibration_students: tuple[tuple[str, str], ...] = ()
        self._calibration_gallery_identity_count = 0
        self._calibration_request: dict[str, str | None] | None = None
        self._calibration_samples = {
            "genuine": _CalibrationAggregate(),
            "impostor": _CalibrationAggregate(),
        }
        self._calibration_last_result: dict[str, object] | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def _update_attendance_gate_locked(
        self, *, now: float | None = None
    ) -> tuple[int, bool]:
        now = time.monotonic() if now is None else now
        was_active = bool(self._camera_test_tokens)
        self._camera_test_tokens = {
            token
            for token in self._camera_test_tokens
            if self._sessions.get(token, 0.0) > now
        }
        active = bool(self._camera_test_tokens)
        if was_active != active:
            self._attendance_epoch += 1
            self._clear_test_feedback_locked()
        return self._attendance_epoch, active

    def _clear_test_feedback_locked(self) -> None:
        self._status["diagnostic_candidate"] = None
        self._identity_candidate = None
        self._identity_state = "paused_for_test"
        self._status["display_name"] = None
        self._status["attendance_result"] = None
        self._attendance_result_at = None
        if self._status["camera_open"]:
            self._status["recognition_state"] = "checking"
            self._status["recognition_reason_code"] = None

    @contextmanager
    def attendance_gate(self) -> Iterator[tuple[int, bool]]:
        """Serialize durable admission against preview lease transitions."""
        with self._lock:
            yield self._update_attendance_gate_locked()

    def _open_session(self, token: str, *, camera_test: bool) -> None:
        with self._lock:
            _, was_active = self._update_attendance_gate_locked()
            self._sessions[token] = time.monotonic() + _PREVIEW_SESSION_TTL_SECONDS
            if camera_test:
                self._camera_test_tokens.add(token)
                if not was_active:
                    self._attendance_epoch += 1
                    self._clear_test_feedback_locked()
                    self.fail_calibration_sample("camera_interrupted")

    def _open_identity_session(self, token: str, operator_token: str) -> None:
        with self._lock:
            expires = time.monotonic() + _IDENTITY_SESSION_TTL_SECONDS
            self._sessions[token] = expires
            self._identity_sessions[token] = (expires, operator_token)
            self._identity_candidate = None
            self._identity_state = "waiting"

    def _prune_identity_locked(self) -> None:
        now = time.monotonic()
        self._identity_sessions = {
            token: value
            for token, value in self._identity_sessions.items()
            if value[0] > now and self._sessions.get(token, 0) > now
        }
        if not self._identity_sessions:
            self._identity_candidate = None
            self._identity_state = "waiting"

    def identity_operator(self) -> tuple[str, str] | None:
        with self._lock:
            self._prune_identity_locked()
            if self._update_attendance_gate_locked()[1] or not self._identity_sessions:
                return None
            token = next(reversed(self._identity_sessions))
            return token, self._identity_sessions[token][1]

    def is_identity_viewer(self, token: str) -> bool:
        with self._lock:
            self._prune_identity_locked()
            return token in self._identity_sessions

    def update_identity_candidate(
        self,
        state: str,
        *,
        display_name: str | None = None,
        student_number: str | None = None,
        class_names: tuple[str, ...] = (),
    ) -> None:
        with self._lock:
            self._prune_identity_locked()
            if not self._identity_sessions or self._update_attendance_gate_locked()[1]:
                self._identity_candidate = None
                return
            self._identity_state = state
            self._identity_candidate = (
                {
                    "display_name": display_name,
                    "student_number": student_number,
                    "class_names": list(class_names),
                }
                if state == "matched" and display_name and student_number
                else None
            )
            self._identity_candidate_at = time.monotonic()

    def identity_status(self, token: str) -> dict[str, object]:
        with self._lock:
            payload = self.status()
            payload.pop("calibration", None)
            payload["display_name"] = None
            payload["diagnostic_candidate"] = None
            payload["attendance_result"] = None
            paused = payload["attendance_suppressed"] is True
            fresh = (
                self.is_identity_viewer(token)
                and payload.get("frame_fresh") is True
                and payload.get("camera_open") is True
                and time.monotonic() - self._identity_candidate_at < 2.0
                and not paused
            )
            payload["identity_candidate"] = self._identity_candidate if fresh else None
            payload["identity_state"] = (
                "paused_for_test" if paused else self._identity_state
            )
            return payload

    def _close_session(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)
            self._identity_sessions.pop(token, None)
            self._prune_identity_locked()
            self._update_attendance_gate_locked()

    def _renew_session(self, token: str) -> bool:
        """Extend only a still-live token; never reinsert an expired or revoked one."""
        with self._lock:
            now = time.monotonic()
            self._sessions = {
                key: expiry for key, expiry in self._sessions.items() if expiry > now
            }
            self._prune_identity_locked()
            if not token or token not in self._sessions:
                self._update_attendance_gate_locked(now=now)
                return False
            # Identity sessions have a hard deadline; only a new Core
            # authorization can extend it. Other preview modes retain renewal.
            if token not in self._identity_sessions:
                self._sessions[token] = now + _PREVIEW_SESSION_TTL_SECONDS
            self._update_attendance_gate_locked(now=now)
            return True

    def status(self) -> dict[str, object]:
        with self._lock:
            _, camera_test = self._update_attendance_gate_locked()
            payload = dict(self._status)
            payload["attendance_suppressed"] = camera_test
            # Expose duration only, never the agent's clock or a frame identifier.
            # A loaded MJPEG element can display its last frame during a stall.
            frame_age = self._jpeg_age_locked()
            payload["frame_age_ms"] = (
                int(frame_age * 1000) if frame_age is not None else None
            )
            payload["frame_fresh"] = (
                frame_age is not None and frame_age < _PREVIEW_FRAME_MAX_AGE_SECONDS
            )
            candidate = payload.get("diagnostic_candidate")
            candidate_updated_at = (
                candidate.get("updated_at") if isinstance(candidate, dict) else None
            )
            if isinstance(candidate, dict) and (
                not isinstance(candidate_updated_at, (int, float))
                or time.time() - candidate_updated_at > 3.0
            ):
                payload["diagnostic_candidate"] = None
                self._status["diagnostic_candidate"] = None
            device_id = self.config.device_id
            payload["device_id"] = str(device_id) if device_id is not None else None
            if camera_test:
                payload["display_name"] = None
                payload["diagnostic_candidate"] = None
                payload["attendance_result"] = None
                if payload["camera_open"]:
                    payload["recognition_state"] = "diagnostic_only"
                    payload["recognition_reason_code"] = None
            else:
                payload["calibration"] = self._calibration_status_locked()
            return payload

    def has_active_viewer(self) -> bool:
        now = time.monotonic()
        with self._lock:
            self._sessions = {
                token: expiry
                for token, expiry in self._sessions.items()
                if expiry > now
            }
            return bool(self._sessions)

    def has_diagnostic_viewer(self) -> bool:
        """Legacy calibration viewers are not identity-preview leases."""
        with self._lock:
            self.has_active_viewer()
            self._prune_identity_locked()
            return any(token not in self._identity_sessions for token in self._sessions)

    def note_kiosk_hint_hit(self) -> None:
        """Record a kiosk-hint poll so face diagnostics keep warming."""
        with self._lock:
            self._last_kiosk_hint_at = time.monotonic()

    def has_kiosk_hint_consumer(self) -> bool:
        """True when the kiosk screen polled the hint within 3 seconds."""
        with self._lock:
            return time.monotonic() - self._last_kiosk_hint_at < 3.0

    def note_kiosk_stream_hit(self) -> None:
        """Record a kiosk-stream connection/frame so JPEG encoding stays on.

        Terpisah dari sesi preview operator: kios publik tidak memegang
        token staf dan tidak boleh membuat sesi operator palsu. Cukup
        dengan menandai konsumen sah, service mengisi buffer JPEG.
        """
        with self._lock:
            self._last_kiosk_stream_at = time.monotonic()

    def has_kiosk_stream_consumer(self) -> bool:
        """True when a kiosk screen consumed the MJPEG stream < 3 detik."""
        with self._lock:
            return time.monotonic() - self._last_kiosk_stream_at < 3.0

    def kiosk_token_ok(self, supplied: str) -> bool:
        """Validate the optional kiosk token (query string, MJPEG-friendly).

        Default kosong = perilaku lama (loopback-only, tanpa token) agar
        instalasi yang sudah jalan tidak rusak. Bila operator mengisi
        ``preview.kiosk_stream_token``/``PRESENSI_EDGE_KIOSK_STREAM_TOKEN``,
        kios wajib mengirim ``?token=`` yang cocok (hmac compare).
        """
        expected = self.settings.kiosk_stream_token
        if not expected:
            # Tanpa token terkonfigurasi: tolak bila deployment mengharuskan
            # token (preview.kiosk_stream_require_token /
            # PRESENSI_EDGE_KIOSK_STREAM_REQUIRE_TOKEN), selain itu tetap
            # loopback-only seperti perilaku lama.
            return not self.settings.kiosk_stream_require_token
        return bool(supplied) and hmac.compare_digest(supplied, expected)

    def kiosk_hint(self) -> dict[str, object]:
        """Build the unauthenticated kiosk hint: generic state, no identity.

        Only loopback callers reach this (enforced in the HTTP handler).
        Never include display names, embeddings, or calibration data here.
        Faces carry coarse normalized boxes and role/quality booleans only.
        Up to 5 faces; empty when the observation is stale. The kiosk can
        show a generic pending state; confirmed records come from Core.

        ``device_id`` identifies THIS agent so the kiosk screen can verify it
        is paired to the right camera (operational identifier, not personal
        data). None when the agent is not provisioned with a device id.
        """
        with self._lock:
            _, camera_test = self._update_attendance_gate_locked()
            status = dict(self._status)
            observation = status.get("camera_observation")
            fresh = self._observation_fresh_locked()
            frame_fresh = self._fresh_jpeg_locked() is not None
            attendance_at = self._attendance_result_at
        face_count = (
            observation.get("face_count") if isinstance(observation, dict) else 0
        )
        if type(face_count) is not int or not fresh:
            face_count = 0
        face_present = face_count > 0
        attendance = status.get("attendance_result")
        pending = (
            not camera_test
            and status.get("session_active") is True
            and status.get("camera_open") is True
            and isinstance(attendance, dict)
            and attendance.get("decision") == "pending"
            and attendance_at is not None
            and time.monotonic() - attendance_at < 5.0
        )
        state = "diagnostic_only" if camera_test else status.get("recognition_state")
        faces: list[dict[str, object]] = []
        if fresh and isinstance(observation, dict):
            raw_faces = observation.get("faces")
            if isinstance(raw_faces, list):
                for entry in raw_faces[:5]:
                    if not isinstance(entry, dict):
                        continue
                    faces.append(
                        {
                            "x": entry.get("x", 0.0),
                            "y": entry.get("y", 0.0),
                            "width": entry.get("width", 0.0),
                            "height": entry.get("height", 0.0),
                            "acceptable": entry.get("acceptable") is True,
                            "role": entry.get("role")
                            if entry.get("role")
                            in {"primary", "background", "ambiguous"}
                            else None,
                        }
                    )
        local_device_id = self.config.device_id
        return {
            "device_id": str(local_device_id) if local_device_id is not None else None,
            "session_active": status.get("session_active") is True,
            "camera_open": status.get("camera_open") is True,
            "frame_fresh": frame_fresh,
            "recognition_state": state if isinstance(state, str) else None,
            "recognition_reason_code": (
                status.get("recognition_reason_code")
                if isinstance(status.get("recognition_reason_code"), str)
                else None
            ),
            "observation_fresh": fresh,
            "face_present": face_present,
            "face_count": face_count,
            "faces": faces,
            "attendance_result": "pending" if pending else None,
            "updated_at": status.get("updated_at"),
        }

    def _observation_fresh_locked(self) -> bool:
        observed_at = self._observation_at
        return observed_at is not None and time.monotonic() - observed_at < 3.0

    def update_calibration_students(
        self,
        students: tuple[tuple[UUID, str], ...],
        *,
        gallery_identity_count: int,
        templates_changed: bool = False,
    ) -> None:
        with self._lock:
            updated_students = tuple(
                (str(student_id), name) for student_id, name in students
            )
            gallery_changed = (
                templates_changed
                or gallery_identity_count != self._calibration_gallery_identity_count
                or {student_id for student_id, _ in updated_students}
                != {student_id for student_id, _ in self._calibration_students}
            )
            self._calibration_students = updated_students
            self._calibration_gallery_identity_count = gallery_identity_count
            if not gallery_changed:
                return
            request_pending = self._calibration_request is not None
            samples_exist = any(
                aggregate.sample_count > 0
                for aggregate in self._calibration_samples.values()
            )
            if not (request_pending or samples_exist):
                return
            # Scores and margins are comparable only within the same gallery.
            # Cancel the in-flight sample and discard BOTH aggregates together.
            self._calibration_request = None
            self._calibration_samples = {
                "genuine": _CalibrationAggregate(),
                "impostor": _CalibrationAggregate(),
            }
            self._calibration_last_result = {
                "phase": "calibration",
                "result": "cancelled" if request_pending else "reset",
                "message": "Acuan wajah berubah; mulai ulang pengambilan sampel.",
            }

    def clear_calibration_session(self) -> None:
        """Discard in-memory diagnostics when the active session is lost or changes."""
        with self._lock:
            self._calibration_request = None
            self._calibration_samples = {
                "genuine": _CalibrationAggregate(),
                "impostor": _CalibrationAggregate(),
            }
            self._calibration_last_result = None
            self._calibration_students = ()
            self._calibration_gallery_identity_count = 0

    def request_calibration_sample(
        self, phase: str, student_id: str | None
    ) -> str | None:
        with self._lock:
            if self._calibration_request is not None:
                return "sample_in_progress"
            if not self._status["camera_open"] or not self._status["session_active"]:
                return "session_unavailable"
            if phase not in {"genuine", "impostor"}:
                return "invalid_phase"
            if phase == "genuine":
                if student_id is None:
                    return "student_required"
                try:
                    normalized_student_id = str(UUID(student_id))
                except ValueError:
                    return "invalid_student"
                if normalized_student_id not in {
                    item_id for item_id, _name in self._calibration_students
                }:
                    return "student_not_in_session"
                student_id = normalized_student_id
            elif student_id is not None:
                return "unexpected_student"
            if self._calibration_samples[phase].sample_count >= 100:
                return "sample_limit"
            self._calibration_request = {
                "phase": phase,
                "student_id": student_id,
            }
            self._calibration_last_result = {
                "phase": phase,
                "result": "pending",
                "message": "Menunggu satu frame berkualitas untuk dinilai.",
            }
            return None

    def calibration_request(self) -> dict[str, str | None] | None:
        with self._lock:
            return (
                dict(self._calibration_request)
                if self._calibration_request is not None
                else None
            )

    def complete_calibration_sample(
        self,
        *,
        top1_similarity: float,
        top1_top2_margin: float,
        expected_identity_match: bool | None,
    ) -> None:
        if (
            not math.isfinite(top1_similarity)
            or not -1 <= top1_similarity <= 1
            or not math.isfinite(top1_top2_margin)
            or not 0 <= top1_top2_margin <= 2
        ):
            self.fail_calibration_sample("invalid_score")
            return
        with self._lock:
            request = self._calibration_request
            if request is None:
                return
            phase = cast(Literal["genuine", "impostor"], request["phase"])
            if (phase == "genuine") != (expected_identity_match is not None):
                self._calibration_request = None
                self._calibration_last_result = {
                    "phase": phase,
                    "result": "retry",
                    "message": "Sampel tidak siap; atur posisi lalu coba lagi.",
                }
                return
            self._calibration_samples[phase].add(
                top1_similarity=top1_similarity,
                top1_top2_margin=top1_top2_margin,
                expected_identity_match=expected_identity_match,
            )
            self._calibration_request = None
            self._calibration_last_result = {
                "phase": phase,
                "result": "sampled",
                "message": (
                    "Sampel siswa cocok dengan identitas yang dipilih."
                    if expected_identity_match is True
                    else "Sampel siswa tidak cocok dengan identitas yang dipilih."
                    if expected_identity_match is False
                    else "Skor relawan non-terdaftar tercatat untuk evaluasi lokal."
                ),
            }

    def fail_calibration_sample(self, reason_code: str) -> None:
        safe_reasons = {
            "no_face",
            "multiple_faces",
            "face_too_small",
            "blurred_face",
            "face_too_dark",
            "face_too_bright",
            "liveness_inconclusive",
            "spoof",
            "face_crop_empty",
            "frame_blurry",
            "lighting_out_of_range",
            "no_candidate",
            "session_unavailable",
            "invalid_score",
            "calibration_error",
            "camera_interrupted",
        }
        reason = reason_code if reason_code in safe_reasons else "try_again"
        with self._lock:
            request = self._calibration_request
            if request is None:
                return
            phase = request["phase"]
            self._calibration_request = None
            self._calibration_last_result = {
                "phase": phase,
                "result": "retry",
                "message": self._calibration_message(reason),
            }

    def reset_calibration(self) -> bool:
        with self._lock:
            if self._calibration_request is not None:
                return False
            self._calibration_samples = {
                "genuine": _CalibrationAggregate(),
                "impostor": _CalibrationAggregate(),
            }
            self._calibration_last_result = None
            return True

    def _calibration_status_locked(self) -> dict[str, object]:
        return {
            "students": [
                {"student_id": student_id, "full_name": name}
                for student_id, name in self._calibration_students
            ],
            "sample_pending": self._calibration_request is not None,
            "gallery_identity_count": self._calibration_gallery_identity_count,
            "margin_interpretable": self._calibration_gallery_identity_count >= 2,
            "last_result": self._calibration_last_result,
            "genuine": self._calibration_group_summary("genuine"),
            "impostor": self._calibration_group_summary("impostor"),
        }

    def _calibration_group_summary(self, phase: str) -> dict[str, object]:
        aggregate = self._calibration_samples[phase]
        summary: dict[str, object] = {"sample_count": aggregate.sample_count}
        if aggregate.sample_count == 0:
            return summary
        summary.update(
            {
                "top1_min": aggregate.top1_min,
                "top1_mean": aggregate.top1_sum / aggregate.sample_count,
                "top1_max": aggregate.top1_max,
            }
        )
        if self._calibration_gallery_identity_count >= 2:
            summary.update(
                {
                    "margin_min": aggregate.margin_min,
                    "margin_mean": aggregate.margin_sum / aggregate.sample_count,
                    "margin_max": aggregate.margin_max,
                }
            )
        if phase == "genuine":
            summary["identity_match_count"] = aggregate.identity_match_count
        return summary

    @staticmethod
    def _calibration_message(reason: str) -> str:
        messages = {
            "no_face": (
                "Model belum menemukan satu wajah; hadapkan wajah ke lensa "
                "dan posisikan utuh di tengah."
            ),
            "multiple_faces": "Pastikan hanya satu orang berada di frame.",
            "face_too_small": "Dekatkan wajah ke kamera.",
            "blurred_face": "Tahan posisi agar gambar lebih tajam.",
            "face_too_dark": "Tambah pencahayaan pada wajah.",
            "face_too_bright": "Kurangi cahaya langsung ke wajah.",
            "spoof": "Sampel ditolak oleh pemeriksaan liveness.",
            "liveness_inconclusive": "Pemeriksaan liveness belum meyakinkan.",
            "face_crop_empty": "Wajah tidak terbaca dengan utuh; atur posisi kamera.",
            "frame_blurry": "Tahan posisi agar gambar lebih tajam.",
            "lighting_out_of_range": "Sesuaikan pencahayaan pada wajah.",
            "no_candidate": "Tidak ada template yang dapat dibandingkan.",
            "session_unavailable": "Sesi praktikum sudah tidak aktif.",
            "invalid_score": "Sampel tidak menghasilkan skor yang valid.",
            "calibration_error": "Uji diagnostik gagal; coba lagi.",
            "camera_interrupted": (
                "Kamera terputus atau dijeda. Ambil sampel baru setelah kamera aktif."
            ),
        }
        return messages.get(reason, "Sampel tidak siap; atur posisi lalu coba lagi.")

    def start(self) -> None:
        if not self.settings.enabled or self._server is not None:
            return
        preview = self
        if not preview.settings.kiosk_stream_require_token or (
            not preview.settings.kiosk_stream_token
        ):
            logging.getLogger(__name__).warning(
                "Endpoint kios berjalan tanpa token wajib "
                "(preview.kiosk_stream_require_token=false atau "
                "preview.kiosk_stream_token kosong). Aktifkan token + "
                "preview.kiosk_allowed_origins untuk deployment sekolah."
            )

        class Handler(BaseHTTPRequestHandler):
            server_version = "PresensiLocalPreview"
            sys_version = ""

            def log_message(self, _format: str, *_args: object) -> None:
                # Keep image, identity and authorization details out of logs.
                return

            def _origin(self) -> str | None:
                origin = self.headers.get("Origin")
                if origin not in preview.settings.allowed_origins:
                    self.send_error(403)
                    return None
                host_header = self.headers.get("Host", "")
                hostname = urlsplit(f"//{host_header}").hostname
                if hostname not in {"localhost", "127.0.0.1", "::1"}:
                    self.send_error(403)
                    return None
                return origin

            def _cors(self, origin: str) -> None:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header(
                    "Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS"
                )
                self.send_header(
                    "Access-Control-Allow-Headers",
                    "Authorization, Content-Type, X-Presensi-Preview-Token, "
                    "X-Presensi-Preview-Device-ID",
                )
                self.send_header("Access-Control-Max-Age", "600")
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("X-Content-Type-Options", "nosniff")

            def _send(
                self,
                status: int,
                body: bytes,
                content_type: str,
                origin: str,
                *,
                frame_sequence: int | None = None,
            ) -> None:
                self.send_response(status)
                self._cors(origin)
                if frame_sequence is not None:
                    self.send_header(
                        "Access-Control-Expose-Headers", _PREVIEW_FRAME_SEQUENCE_HEADER
                    )
                    self.send_header(
                        _PREVIEW_FRAME_SEQUENCE_HEADER, str(frame_sequence)
                    )
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_json(
                self, status: int, payload: dict[str, object], origin: str
            ) -> None:
                self._send(
                    status,
                    json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                    "application/json; charset=utf-8",
                    origin,
                )

            def _read_json_body(self) -> dict[str, object] | int | None:
                try:
                    content_length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    return None
                if content_length < 0 or content_length > 2048:
                    return 413
                try:
                    payload = json.loads(self.rfile.read(content_length))
                except ValueError:
                    return None
                if not isinstance(payload, dict) or not all(
                    isinstance(key, str) for key in payload
                ):
                    return None
                return cast(dict[str, object], payload)

            def _authorized_token(self, supplied: str) -> bool:
                return preview._renew_session(supplied)

            def _authorized(self) -> bool:
                supplied = self.headers.get("X-Presensi-Preview-Token", "")
                return self._authorized_token(supplied)

            def _loopback_host_ok(self) -> bool:
                host_header = self.headers.get("Host", "")
                hostname = urlsplit(f"//{host_header}").hostname
                return hostname in {"localhost", "127.0.0.1", "::1"}

            def _kiosk_cors_headers(self, origin: str | None) -> None:
                # Bila preview.kiosk_allowed_origins dikonfigurasi (deployment
                # sekolah), hanya origin dalam daftar yang menerima ACAO;
                # origin lain tidak menerima header sehingga diblokir browser.
                # Bila kosong (legacy): refleksikan origin karena bind
                # loopback-only sudah membatasi ke PC ini.
                allowlist = preview.settings.kiosk_allowed_origins
                if allowlist:
                    if origin in allowlist:
                        self.send_header("Access-Control-Allow-Origin", origin)
                        self.send_header("Vary", "Origin")
                elif origin:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                else:
                    # Tanpa Origin (tag <img>/curl): CORS tidak relevan.
                    self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Cache-Control", "no-store, max-age=0")

            def _send_kiosk_preflight(self) -> None:
                origin = self.headers.get("Origin")
                allowlist = preview.settings.kiosk_allowed_origins
                if allowlist and origin not in allowlist:
                    self.send_error(403)
                    return
                self.send_response(204)
                self._kiosk_cors_headers(origin)
                self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
                self.send_header("Access-Control-Max-Age", "600")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _serve_kiosk_hint(self) -> None:
                # Tanpa Origin allowlist: hanya Host loopback yang diterima,
                # dan payload tidak memuat identitas. Bila kiosk_stream_token
                # dikonfigurasi, wajib ?token= yang cocok (401 bila salah).
                if not self._loopback_host_ok():
                    self.send_error(403)
                    return
                supplied = dict(parse_qsl(urlsplit(self.path).query)).get("token", "")
                if not preview.kiosk_token_ok(supplied):
                    self.send_error(401)
                    return
                preview.note_kiosk_hint_hit()
                body = json.dumps(preview.kiosk_hint(), separators=(",", ":")).encode(
                    "utf-8"
                )
                self.send_response(200)
                self._kiosk_cors_headers(self.headers.get("Origin"))
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _serve_kiosk_stream(self) -> None:
                # MJPEG loopback untuk layar kiosk di PC yang sama.
                # Single-owner: browser kiosk TIDAK membuka kamera sendiri;
                # frame yang ditampilkan adalah frame agent yang sama dengan
                # inference. Tidak memuat identitas; hanya piksel JPEG.
                # Token opsional: bila kiosk_stream_token dikonfigurasi,
                # kios wajib ?token= yang cocok (401 bila salah).
                if not self._loopback_host_ok():
                    self.send_error(403)
                    return
                supplied = dict(parse_qsl(urlsplit(self.path).query)).get("token", "")
                if not preview.kiosk_token_ok(supplied):
                    self.send_error(401)
                    return
                # Buka stream sebelum frame pertama tiba. Membalas 503 di sini
                # memicu retry dan polling berulang, lalu membuat preview
                # tersendat tepat saat kamera baru mulai aktif.
                preview.note_kiosk_stream_hit()
                preview.note_kiosk_hint_hit()
                self.send_response(200)
                self._kiosk_cors_headers(self.headers.get("Origin"))
                self.send_header(
                    "Content-Type",
                    "multipart/x-mixed-replace; boundary=presensi-frame",
                )
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()
                boundary = b"--presensi-frame\r\n"
                min_interval = 1.0 / max(1, min(30, preview.config.camera.fps))
                last_sent_sequence = 0
                last_consumer_note_at = time.monotonic()
                try:
                    while True:
                        with preview._frame_condition:
                            jpeg = preview._fresh_jpeg_locked()
                            sequence = preview._jpeg_sequence
                            if jpeg is None or sequence <= last_sent_sequence:
                                preview._frame_condition.wait(timeout=min_interval)
                                jpeg = None
                        if jpeg is None:
                            now = time.monotonic()
                            if now - last_consumer_note_at >= 1.0:
                                preview.note_kiosk_stream_hit()
                                preview.note_kiosk_hint_hit()
                                last_consumer_note_at = now
                            continue
                        part = (
                            boundary
                            + b"Content-Type: image/jpeg\r\nContent-Length: "
                            + str(len(jpeg)).encode()
                            + b"\r\n\r\n"
                            + jpeg
                            + b"\r\n"
                        )
                        self.wfile.write(part)
                        self.wfile.flush()
                        last_sent_sequence = sequence
                        preview.note_kiosk_stream_hit()
                        preview.note_kiosk_hint_hit()
                except (BrokenPipeError, ConnectionResetError):
                    return

            def _serve_stream(self, supplied: str) -> None:
                # MJPEG multipart: satu koneksi HTTP untuk semua frame,
                # tanpa handshake per-frame seperti polling /v1/frame.jpg.
                # <img> tidak bisa mengirim header kustom, jadi token lewat
                # query; Host loopback + token tetap diperiksa.
                if not self._loopback_host_ok():
                    self.send_error(403)
                    return
                if not self._authorized_token(supplied):
                    self.send_error(401)
                    return
                origin = self.headers.get("Origin")
                if origin is not None:
                    origin = self._origin()
                    if origin is None:
                        return
                self.send_response(200)
                if origin is not None:
                    self._cors(origin)
                self.send_header(
                    "Content-Type",
                    "multipart/x-mixed-replace; boundary=presensi-frame",
                )
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()
                boundary = b"--presensi-frame\r\n"
                min_interval = 1.0 / max(1, min(30, preview.config.camera.fps))
                last_sent_sequence = 0
                try:
                    while True:
                        with preview._frame_condition:
                            jpeg = preview._fresh_jpeg_locked()
                            sequence = preview._jpeg_sequence
                            expiry = preview._sessions.get(supplied)
                            if expiry is None or expiry <= time.monotonic():
                                preview._update_attendance_gate_locked()
                                return
                            if jpeg is None or sequence <= last_sent_sequence:
                                preview._frame_condition.wait(timeout=min_interval)
                                jpeg = None
                        if jpeg is None:
                            continue
                        part = (
                            boundary
                            + b"Content-Type: image/jpeg\r\nContent-Length: "
                            + str(len(jpeg)).encode()
                            + b"\r\n\r\n"
                            + jpeg
                            + b"\r\n"
                        )
                        self.wfile.write(part)
                        self.wfile.flush()
                        last_sent_sequence = sequence
                        # Sending can block while another request closes the
                        # lease. A late write must not resurrect that token.
                        if not preview._renew_session(supplied):
                            return
                except (BrokenPipeError, ConnectionResetError):
                    return

            def do_OPTIONS(self) -> None:
                if urlsplit(self.path).path in ("/v1/kiosk-hint", "/v1/kiosk-stream"):
                    if not self._loopback_host_ok():
                        self.send_error(403)
                        return
                    self._send_kiosk_preflight()
                    return
                origin = self._origin()
                if origin is None:
                    return
                self.send_response(204)
                self._cors(origin)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self) -> None:
                origin = self._origin()
                if origin is None:
                    return
                camera_test = self.path == _CAMERA_TEST_SESSION_PATH
                identity_preview = self.path == _IDENTITY_SESSION_PATH
                if (
                    self.path != "/v1/session"
                    and not camera_test
                    and not identity_preview
                ):
                    if self.path != "/v1/calibration-sample":
                        self._send_json(404, {"error": "not_found"}, origin)
                        return
                    if not self._authorized():
                        self._send_json(401, {"error": "unauthorized"}, origin)
                        return
                    if preview.is_identity_viewer(
                        self.headers.get("X-Presensi-Preview-Token", "")
                    ):
                        self._send_json(
                            403, {"error": "identity_preview_read_only"}, origin
                        )
                        return
                    payload = self._read_json_body()
                    if isinstance(payload, int):
                        self._send_json(payload, {"error": "request_too_large"}, origin)
                        return
                    if payload is None:
                        self._send_json(400, {"error": "invalid_request"}, origin)
                        return
                    phase = payload.get("phase")
                    raw_student_id = payload.get("student_id")
                    student_id = (
                        raw_student_id if isinstance(raw_student_id, str) else None
                    )
                    if raw_student_id is not None and student_id is None:
                        self._send_json(400, {"error": "invalid_student"}, origin)
                        return
                    error = preview.request_calibration_sample(
                        phase if isinstance(phase, str) else "", student_id
                    )
                    if error is not None:
                        status = (
                            409
                            if error in {"sample_in_progress", "sample_limit"}
                            else 400
                        )
                        self._send_json(status, {"error": error}, origin)
                        return
                    self._send_json(202, {"queued": True}, origin)
                    return
                authorization = self.headers.get("Authorization", "")
                scheme, separator, operator_token = authorization.partition(" ")
                if (
                    scheme.lower() != "bearer"
                    or not separator
                    or not operator_token.strip()
                ):
                    self._send_json(
                        401, {"error": "operator_authentication_required"}, origin
                    )
                    return
                operator_token = operator_token.strip()
                try:
                    response = httpx.get(
                        f"{preview.config.api.base_url}/api/v1/auth/me",
                        headers={"Authorization": f"Bearer {operator_token}"},
                        timeout=preview.config.api.timeout_seconds,
                        trust_env=False,
                    )
                    account = response.json() if response.is_success else None
                except (httpx.HTTPError, ValueError):
                    account = None
                if not isinstance(account, dict):
                    self._send_json(403, {"error": "operator_not_authorized"}, origin)
                    return
                roles = account.get("roles")
                if (
                    not isinstance(roles, list)
                    or not all(isinstance(role, str) for role in roles)
                    or not {"ADMIN", "LABORANT"}.intersection(roles)
                    or account.get("must_change_password")
                ):
                    self._send_json(403, {"error": "operator_not_authorized"}, origin)
                    return
                if camera_test or identity_preview:
                    device_headers = self.headers.get_all(
                        "X-Presensi-Preview-Device-ID"
                    )
                    if not device_headers or not device_headers[0].strip():
                        self._send_json(
                            400, {"error": "preview_device_required"}, origin
                        )
                        return
                    try:
                        if len(device_headers) != 1:
                            raise ValueError("ambiguous device ID")
                        expected_device_id = UUID(device_headers[0].strip())
                    except ValueError:
                        self._send_json(
                            400, {"error": "invalid_preview_device_id"}, origin
                        )
                        return
                    if expected_device_id != preview.config.device_id:
                        self._send_json(
                            409, {"error": "preview_device_mismatch"}, origin
                        )
                        return
                if identity_preview:
                    authorize = preview._identity_authorizer
                    if authorize is None or not authorize(operator_token):
                        self._send_json(
                            403, {"error": "identity_preview_not_authorized"}, origin
                        )
                        return
                preview_token = secrets.token_urlsafe(32)
                if identity_preview:
                    preview._open_identity_session(preview_token, operator_token)
                else:
                    preview._open_session(preview_token, camera_test=camera_test)
                self._send_json(
                    201,
                    {
                        "preview_token": preview_token,
                        "expires_in_seconds": int(
                            _IDENTITY_SESSION_TTL_SECONDS
                            if identity_preview
                            else _PREVIEW_SESSION_TTL_SECONDS
                        ),
                        **({"attendance_suppressed": True} if camera_test else {}),
                        **({"identity_preview": True} if identity_preview else {}),
                    },
                    origin,
                )

            def do_DELETE(self) -> None:
                origin = self._origin()
                if origin is None:
                    return
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"}, origin)
                    return
                if self.path == "/v1/session":
                    supplied = self.headers.get("X-Presensi-Preview-Token", "")
                    preview._close_session(supplied)
                    self._send_json(200, {"closed": True}, origin)
                    return
                if self.path != "/v1/calibration":
                    self._send_json(404, {"error": "not_found"}, origin)
                    return
                if preview.is_identity_viewer(
                    self.headers.get("X-Presensi-Preview-Token", "")
                ):
                    self._send_json(
                        403, {"error": "identity_preview_read_only"}, origin
                    )
                    return
                if not preview.reset_calibration():
                    self._send_json(409, {"error": "sample_in_progress"}, origin)
                    return
                self._send_json(200, {"cleared": True}, origin)

            def do_GET(self) -> None:
                path_only = urlsplit(self.path).path
                if path_only == "/v1/kiosk-hint":
                    self._serve_kiosk_hint()
                    return
                if path_only == "/v1/kiosk-stream":
                    self._serve_kiosk_stream()
                    return
                if path_only == "/v1/stream":
                    # <img> tidak mengirim Origin/header kustom: cukup cek
                    # Host loopback + token query di dalam _serve_stream.
                    supplied = dict(parse_qsl(urlsplit(self.path).query)).get(
                        "token", ""
                    )
                    self._serve_stream(supplied)
                    return
                origin = self._origin()
                if origin is None:
                    return
                if self.path == "/v1/status":
                    # Authenticate the token and snapshot its suppression
                    # state atomically; don't hold the lock over socket I/O.
                    with preview._lock:
                        payload = None
                        if self._authorized():
                            supplied = self.headers.get("X-Presensi-Preview-Token", "")
                            payload = (
                                preview.identity_status(supplied)
                                if preview.is_identity_viewer(supplied)
                                else preview.status()
                            )
                    if payload is None:
                        self._send_json(401, {"error": "unauthorized"}, origin)
                    else:
                        self._send_json(200, payload, origin)
                    return
                if not self._authorized():
                    self._send_json(401, {"error": "unauthorized"}, origin)
                    return
                if self.path == "/v1/frame.jpg":
                    with preview._lock:
                        jpeg = preview._fresh_jpeg_locked()
                        sequence = preview._jpeg_sequence
                    if jpeg is None:
                        self._send_json(
                            503, {"error": "camera_frame_unavailable"}, origin
                        )
                        return
                    self._send(200, jpeg, "image/jpeg", origin, frame_sequence=sequence)
                    return
                self._send_json(404, {"error": "not_found"}, origin)

        try:
            server = ThreadingHTTPServer(
                (self.settings.bind_host, self.settings.port), Handler
            )
        except OSError:
            raise
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="edge-local-camera-preview",
            daemon=True,
        )
        self._thread.start()

    def _jpeg_age_locked(self) -> float | None:
        if self._jpeg_frame is None:
            return None
        return max(0.0, time.monotonic() - self._last_frame_at)

    def _fresh_jpeg_locked(self) -> bytes | None:
        """Read the cache while holding its lock; HTTP success means a fresh frame."""
        age = self._jpeg_age_locked()
        if age is None or age >= _PREVIEW_FRAME_MAX_AGE_SECONDS:
            return None
        return self._jpeg_frame

    def _can_publish_frame_locked(self, frame_at: float) -> bool:
        return (
            frame_at > self._frames_invalid_before
            and time.monotonic() - frame_at < _PREVIEW_FRAME_MAX_AGE_SECONDS
        )

    def update_frame(self, frame: object, *, captured_at: float | None = None) -> bool:
        frame_at = time.monotonic() if captured_at is None else captured_at
        # Skip expensive resize/encode when this frame cannot be served anyway.
        # Recheck after the encode: a clear or a timeout can occur meanwhile.
        with self._lock:
            if not self._can_publish_frame_locked(frame_at):
                return False
        try:
            import cv2

            image = cast(Any, frame)
            height, width = image.shape[:2]
            if width > self.settings.max_width:
                target_height = max(1, round(height * self.settings.max_width / width))
                image = cv2.resize(
                    image,
                    (self.settings.max_width, target_height),
                    interpolation=cv2.INTER_AREA,
                )
            ok, encoded = cv2.imencode(
                ".jpg",
                image,
                [cv2.IMWRITE_JPEG_QUALITY, self.settings.jpeg_quality],
            )
            if not ok:
                return False
            jpeg = encoded.tobytes()
        except Exception:
            # A failed preview encode must not interrupt camera capture or inference.
            return False
        with self._frame_condition:
            # A slow encoder or a concurrent camera pause/disconnect must not
            # republish an old frame as the first image of a new camera cycle.
            if not self._can_publish_frame_locked(frame_at):
                return False
            self._jpeg_frame = jpeg
            self._last_frame_at = frame_at
            self._jpeg_sequence += 1
            self._frame_condition.notify_all()
        return True

    def clear_frame(self) -> None:
        with self._frame_condition:
            self._jpeg_frame = None
            self._last_frame_at = 0.0
            self._frames_invalid_before = time.monotonic()
            self._observation_at = None
            self._status["camera_observation"] = {
                "state": "unavailable",
                "message": "Frame kamera terputus.",
                "frame_width": 0,
                "frame_height": 0,
                "face_count": 0,
                "faces": [],
            }
            self._frame_condition.notify_all()
            self._status["diagnostic_candidate"] = None
            self._identity_candidate = None

    def update_status(self, **values: object) -> None:
        with self._lock:
            self._status.update(values)
            if values.get("camera_open") is False:
                # Cancel the pending probe atomically with closing acceptance
                # of new requests. Finished diagnostic aggregates stay intact.
                self.fail_calibration_sample("camera_interrupted")
            self._status["updated_at"] = time.time()

    def update_diagnostic_candidate(
        self,
        display_name: str | None,
        similarity: float | None,
        class_name: str | None = None,
    ) -> None:
        """Publish a transient top candidate to the authenticated operator preview."""
        candidate: dict[str, object] | None = None
        if (
            isinstance(display_name, str)
            and isinstance(similarity, (int, float))
            and math.isfinite(similarity)
            and -1 <= similarity <= 1
        ):
            safe_name = "".join(char for char in display_name if char.isprintable())
            safe_name = safe_name.strip()[:120]
            if safe_name:
                candidate = {
                    "display_name": safe_name,
                    "similarity": float(similarity),
                    "class_name": (
                        "".join(char for char in class_name if char.isprintable())[:160]
                        if isinstance(class_name, str)
                        else ""
                    ),
                    "updated_at": time.time(),
                }
        with self._lock:
            self._status["diagnostic_candidate"] = candidate
            self._status["updated_at"] = time.time()

    def update_camera_observation(self, payload: dict[str, object]) -> None:
        """Publish only bounded face boxes and quality signals to the local preview."""
        allowed_states = {
            "pending",
            "ready",
            "adjust",
            "no_face",
            "multiple_faces",
            "unavailable",
        }
        state = payload.get("state")
        if not isinstance(state, str) or state not in allowed_states:
            state = "unavailable"
        message = payload.get("message")
        if not isinstance(message, str) or len(message) > 240:
            message = "Pemeriksaan kamera tidak tersedia."
        frame_width = payload.get("frame_width")
        frame_height = payload.get("frame_height")
        face_count = payload.get("face_count")
        safe_faces: list[dict[str, object]] = []
        faces = payload.get("faces")
        if isinstance(faces, list):
            for face in faces[:10]:
                if not isinstance(face, dict):
                    continue
                box = {key: face.get(key) for key in ("x", "y", "width", "height")}
                if not all(
                    isinstance(value, (int, float)) and 0 <= value <= 1
                    for value in box.values()
                ):
                    continue
                safe_face: dict[str, object] = box
                role = face.get("role")
                if role in {"primary", "background", "ambiguous"}:
                    safe_face["role"] = role
                    safe_face["is_primary"] = role == "primary"
                raw_landmarks = face.get("landmarks")
                if isinstance(raw_landmarks, list):
                    safe_landmarks: list[list[float]] = []
                    for point in raw_landmarks[:5]:
                        if not isinstance(point, list) or len(point) < 2:
                            continue
                        x, y = point[0], point[1]
                        if (
                            isinstance(x, (int, float))
                            and math.isfinite(x)
                            and 0 <= x <= 1
                            and isinstance(y, (int, float))
                            and math.isfinite(y)
                            and 0 <= y <= 1
                        ):
                            safe_landmarks.append([float(x), float(y)])
                    if len(safe_landmarks) == 5:
                        safe_face["landmarks"] = safe_landmarks
                detection_confidence = face.get("detection_confidence")
                if (
                    isinstance(detection_confidence, (int, float))
                    and math.isfinite(detection_confidence)
                    and 0 <= detection_confidence <= 1
                ):
                    safe_face["detection_confidence"] = float(detection_confidence)
                acceptable = face.get("acceptable")
                safe_face["acceptable"] = acceptable is True
                score = face.get("quality_score")
                if isinstance(score, (int, float)) and 0 <= score <= 1:
                    safe_face["quality_score"] = float(score)
                reason_codes = face.get("reason_codes")
                safe_face["reason_codes"] = (
                    [code[:40] for code in reason_codes[:6] if isinstance(code, str)]
                    if isinstance(reason_codes, list)
                    else []
                )
                for key in ("face_pixels", "sharpness", "brightness"):
                    value = face.get(key)
                    if isinstance(value, (int, float)) and math.isfinite(value):
                        safe_face[key] = float(value)
                for key in (
                    "min_face_pixels",
                    "min_sharpness",
                    "min_brightness",
                    "max_brightness",
                ):
                    value = face.get(key)
                    if isinstance(value, (int, float)) and math.isfinite(value):
                        safe_face[key] = float(value)
                safe_faces.append(safe_face)
        observation = {
            "state": state,
            "message": message,
            "frame_width": frame_width if type(frame_width) is int else 0,
            "frame_height": frame_height if type(frame_height) is int else 0,
            "face_count": face_count if type(face_count) is int else len(safe_faces),
            "faces": safe_faces,
        }
        with self._lock:
            self._status["camera_observation"] = observation
            self._observation_at = time.monotonic()
            self._status["updated_at"] = time.time()

    def update_camera_metrics(self, payload: dict[str, object]) -> None:
        """Publish bounded operational measurements; never accept image data."""
        metrics: dict[str, object] = {}
        for key in ("frame_width", "frame_height"):
            value = payload.get(key)
            metrics[key] = value if type(value) is int and 1 <= value <= 8192 else None
        for key in ("capture_fps", "requested_fps", "driver_fps"):
            value = payload.get(key)
            metrics[key] = (
                round(float(value), 1)
                if isinstance(value, (int, float))
                and math.isfinite(value)
                and 0 <= value <= 240
                else None
            )
        quality_state = payload.get("quality_state")
        allowed_states = {
            "not_checked",
            "ready",
            "adjust",
            "no_face",
            "multiple_faces",
            "unavailable",
        }
        metrics["quality_state"] = (
            quality_state
            if isinstance(quality_state, str) and quality_state in allowed_states
            else "unavailable"
        )
        quality_source = payload.get("quality_source")
        metrics["quality_source"] = (
            quality_source
            if isinstance(quality_source, str)
            and quality_source in {"face_check", "frame_filter"}
            else None
        )
        for key in ("quality_checked_at", "measured_at"):
            value = payload.get(key)
            metrics[key] = value[:64] if isinstance(value, str) else None
        with self._lock:
            self._status["camera_metrics"] = metrics
            self._status["updated_at"] = time.time()

    def update_attendance_result(
        self,
        decision: str | None,
        attendance_status: str | None = None,
        display_name: str | None = None,
        class_name: str | None = None,
    ) -> None:
        result: dict[str, str | float | None] | None
        if decision is None:
            result = None
        elif decision == "pending":
            result = {"decision": decision, "attendance_status": None}
        elif decision in {
            "already_recorded",
            "confirmation_unavailable",
            "delivery_failed",
        }:
            result = {"decision": decision, "attendance_status": None}
            if isinstance(display_name, str):
                safe_name = "".join(char for char in display_name if char.isprintable())
                safe_name = safe_name.strip()[:120]
                if safe_name:
                    result["display_name"] = safe_name
            if isinstance(class_name, str):
                safe_class_name = "".join(
                    char for char in class_name if char.isprintable()
                ).strip()[:160]
                if safe_class_name:
                    result["class_name"] = safe_class_name
        elif decision == "recorded" and attendance_status in {"present", "late"}:
            result = {"decision": decision, "attendance_status": attendance_status}
            if isinstance(display_name, str):
                safe_name = "".join(char for char in display_name if char.isprintable())
                safe_name = safe_name.strip()[:120]
                if safe_name:
                    result["display_name"] = safe_name
            if isinstance(class_name, str):
                safe_class_name = "".join(
                    char for char in class_name if char.isprintable()
                ).strip()[:160]
                if safe_class_name:
                    result["class_name"] = safe_class_name
        elif decision == "not_recorded":
            result = {"decision": decision, "attendance_status": None}
        else:
            result = None
        if result is not None:
            result["updated_at"] = time.time()
        with self._lock:
            self._status["attendance_result"] = result
            self._attendance_result_at = (
                time.monotonic() if result is not None else None
            )
            self._status["updated_at"] = time.time()

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        with self._lock:
            self._sessions.clear()
            self._update_attendance_gate_locked()
            self._observation_at = None
            self._attendance_result_at = None
            self._jpeg_frame = None
            self._last_frame_at = 0.0
            self._frames_invalid_before = time.monotonic()


__all__ = ["LocalCameraPreview"]
