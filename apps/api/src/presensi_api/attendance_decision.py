from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from presensi_api.api.errors import ApiProblem
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.api.v1.schemas.attendance import (
    AttendanceDecisionReason,
    AttendanceRecordResponse,
    AttendanceSource,
    AttendanceStatus,
    RecognitionEventDecisionResponse,
    RecognitionEventRequest,
    RecognitionOutcome,
)
from presensi_api.db.models import (
    AttendanceRecord,
    AttendanceSession,
    Device,
    PracticumSchedule,
    RecognitionEvent,
    SessionStudent,
    Student,
)
from presensi_api.display_notify import (
    notify_display_changed,
    pg_notify_display_changed,
)
from presensi_api.session_lifecycle import (
    as_utc,
    close_expired_sessions,
    scheduled_start_at,
)

# Clock-skew allowance for device-reported event timestamps, in seconds.
# Events stamped further in the future than this are rejected so a device
# with a misconfigured clock cannot corrupt present/late decisions or
# activity ordering. Rejections are 4xx, so edge agents dead-letter them
# instead of retrying.
DEFAULT_EVENT_FUTURE_SKEW_SECONDS = 300
MAX_EVENT_FUTURE_SKEW_SECONDS = 3600

KIOSK_REPEAT_WINDOW = timedelta(seconds=4)
KIOSK_REPEAT_METADATA_KEY = "kiosk_confirmed_repeat"


def event_future_skew_seconds() -> int:
    raw = os.getenv(
        "PRESENSI_EVENT_FUTURE_SKEW_SECONDS",
        str(DEFAULT_EVENT_FUTURE_SKEW_SECONDS),
    )
    try:
        configured = int(raw)
    except ValueError:
        return DEFAULT_EVENT_FUTURE_SKEW_SECONDS
    return min(max(configured, 0), MAX_EVENT_FUTURE_SKEW_SECONDS)


def _request_fingerprint(request: RecognitionEventRequest) -> str:
    canonical = json.dumps(
        request.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _metadata(event: RecognitionEvent) -> dict[str, object]:
    return dict(event.quality_metadata)


def _recorded_decision(metadata: dict[str, object]) -> bool:
    """True bila metadata event sendiri mencatat kehadiran (idempoten aman)."""
    decision = cast(dict[str, object], metadata.get("attendance_decision", {}))
    return decision.get("decision") == "attendance_recorded"


def _response_for_event(
    session: Session,
    event: RecognitionEvent,
    *,
    replayed: bool,
) -> RecognitionEventDecisionResponse:
    metadata = _metadata(event)
    reported_outcome = metadata.get("reported_outcome", event.outcome)
    outcome = cast(RecognitionOutcome, reported_outcome)
    record = session.scalar(
        select(AttendanceRecord).where(
            AttendanceRecord.recognition_event_id == event.id
        )
    )
    if record is None and event.recognized_student_id is not None:
        # Edit manual melepas tautan event (kontrak: manual -> event NULL).
        # Retry edge dengan event_uuid sama harus tetap idempoten, tetapi
        # HANYA bila event ini sendiri yang mencatat kehadiran: event yang
        # memang no_attendance tidak boleh mengklaim record milik event lain.
        recorded = _recorded_decision(metadata)
        if recorded:
            record = session.scalar(
                select(AttendanceRecord).where(
                    AttendanceRecord.session_id == event.session_id,
                    AttendanceRecord.student_id == event.recognized_student_id,
                )
            )
    if record is not None:
        attendance = AttendanceRecordResponse(
            id=record.id,
            session_id=record.session_id,
            student_id=record.student_id,
            status=cast(AttendanceStatus, record.status),
            source=cast(AttendanceSource, record.source),
            recognition_event_id=record.recognition_event_id,
            recorded_at=as_utc(record.recorded_at),
            # Canonicalize the offset so a replay matches a fresh response
            # even when the incoming event used local time and DB stored UTC.
            occurred_at=as_utc(record.occurred_at).astimezone(UTC)
            if record.occurred_at is not None
            else None,
            rule_version=record.rule_version,
            note=record.note,
        )
        return RecognitionEventDecisionResponse(
            event_id=event.event_uuid,
            recognition_event_id=event.id,
            outcome=outcome,
            decision="attendance_recorded",
            reason=None,
            attendance=attendance,
            replayed=replayed,
        )

    decision = metadata.get("attendance_decision")
    reason: AttendanceDecisionReason | None = None
    if isinstance(decision, dict):
        saved_reason = decision.get("reason")
        if isinstance(saved_reason, str):
            reason = cast(AttendanceDecisionReason, saved_reason)
    return RecognitionEventDecisionResponse(
        event_id=event.event_uuid,
        recognition_event_id=event.id,
        outcome=outcome,
        decision="no_attendance",
        reason=reason,
        attendance=None,
        replayed=replayed,
    )


def _idempotent_response(
    session: Session,
    existing: RecognitionEvent,
    request: RecognitionEventRequest,
) -> RecognitionEventDecisionResponse:
    metadata = _metadata(existing)
    if metadata.get("idempotency_fingerprint") != _request_fingerprint(request):
        raise ApiProblem(
            409,
            "event_id_reused",
            "The event_id has already been used with a different payload.",
        )
    return _response_for_event(session, existing, replayed=True)


def decide_recognition_event(
    db: Session,
    request: RecognitionEventRequest,
    principal: AuthenticatedUser | None,
) -> RecognitionEventDecisionResponse:
    """Persist one AI event and create a final record only when domain rules pass."""
    request_now = datetime.now(UTC)
    # Persist the absolute capture time consistently on backends such as
    # SQLite that discard the UTC offset from timezone-aware timestamps.
    captured_at = as_utc(request.occurred_at).astimezone(UTC)
    skew_cutoff = request_now + timedelta(seconds=event_future_skew_seconds())
    if captured_at > skew_cutoff:
        raise ApiProblem(
            422,
            "event_occurred_at_in_future",
            "Stempel waktu event berada di masa depan; periksa jam perangkat.",
        )
    close_expired_sessions(db, session_id=request.session_id)
    attendance_session = db.scalar(
        select(AttendanceSession)
        .where(AttendanceSession.id == request.session_id)
        .with_for_update()
    )
    if attendance_session is None:
        raise ApiProblem(404, "session_not_found", "Sesi presensi tidak ditemukan.")

    device = db.get(Device, request.device_id)
    if device is None:
        raise ApiProblem(404, "device_not_found", "Perangkat tidak ditemukan.")
    schedule = db.get(PracticumSchedule, attendance_session.practicum_schedule_id)
    if schedule is None:
        raise ApiProblem(404, "session_not_found", "Sesi presensi tidak ditemukan.")

    existing = db.scalar(
        select(RecognitionEvent).where(RecognitionEvent.event_uuid == request.event_id)
    )
    if existing is not None:
        return _idempotent_response(db, existing, request)

    candidate = (
        db.get(Student, request.student_id) if request.student_id is not None else None
    )
    candidate_exists = request.student_id is None or candidate is not None
    stored_outcome = request.outcome
    if request.outcome == "matched" and not candidate_exists:
        # Keep the event auditable without violating the candidate FK/check constraint.
        stored_outcome = "error"

    metadata: dict[str, object] = {
        "idempotency_fingerprint": _request_fingerprint(request),
        "liveness_passed": request.liveness_passed,
        "liveness_score": (
            float(request.liveness_score)
            if request.liveness_score is not None
            else None
        ),
        "reported_outcome": request.outcome,
        "reported_student_id": str(request.student_id)
        if request.student_id is not None
        else None,
    }
    event = RecognitionEvent(
        event_uuid=request.event_id,
        session_id=request.session_id,
        device_id=request.device_id,
        recognized_student_id=candidate.id if candidate is not None else None,
        occurred_at=captured_at,
        outcome=stored_outcome,
        model_name=request.model_name,
        model_version=request.model_version,
        confidence=request.confidence,
        similarity=request.similarity,
        margin=request.margin,
        quality_metadata=metadata,
    )
    db.add(event)
    try:
        # A concurrent delivery of the same event_id can slip past the
        # pre-check above; the savepoint keeps the UNIQUE(event_uuid)
        # violation from aborting the session, and the winner's row decides
        # the replay response (mirrors the attendance-record race below).
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        # Detach the loser so the re-query below does not autoflush it into
        # a second UNIQUE violation before it can read the winner's row.
        db.expunge(event)
        raced = db.scalar(
            select(RecognitionEvent).where(
                RecognitionEvent.event_uuid == request.event_id
            )
        )
        if raced is None:
            raise
        return _idempotent_response(db, raced, request)
    # Replaying a buffered event does not refresh camera heartbeat telemetry.
    device.model_version = request.model_version

    reason: AttendanceDecisionReason | None = None
    if principal is not None and RoleCode.ADMIN not in principal.roles:
        from presensi_api.api.security.scope import (
            laborant_lab_ids as _dll,
        )
        from presensi_api.api.security.scope import (
            teacher_class_ids as _dtc,
        )

        _allowed = True
        if RoleCode.TEACHER in principal.roles:
            _allowed = schedule.teacher_user_id == principal.id or (
                schedule.class_id in _dtc(db, principal.id)
            )
        elif RoleCode.LABORANT in principal.roles:
            _allowed = schedule.laboratory_id in _dll(db, principal.id)
        else:
            _allowed = False
        if not _allowed:
            reason = "session_not_accessible"
    if reason is None and not device.is_active:
        reason = "device_inactive"
    elif not device.camera_enabled:
        reason = "device_camera_disabled"
    elif device.laboratory_id != schedule.laboratory_id:
        reason = "device_laboratory_mismatch"
    elif attendance_session.status not in (
        "active",
        "manual_override",
    ) or captured_at < as_utc(attendance_session.opened_at):
        # A delayed delivery cannot turn a pre-opening capture into attendance.
        # Automatic grace still starts from the scheduled time, not opened_at.
        reason = "session_inactive"
    elif not candidate_exists:
        reason = "student_not_found"
    elif (
        request.student_id is not None
        and db.get(
            SessionStudent,
            {"session_id": request.session_id, "student_id": request.student_id},
        )
        is None
    ):
        reason = "student_not_in_session_roster"
    elif request.outcome != "matched":
        reason = "recognition_not_matched"
    elif request.liveness_passed is False:
        reason = "liveness_failed"
    else:
        existing_record = db.scalar(
            select(AttendanceRecord).where(
                AttendanceRecord.session_id == request.session_id,
                AttendanceRecord.student_id == request.student_id,
            )
        )
        if existing_record is not None:
            reason = "attendance_already_recorded"

    if reason is None:
        assert request.student_id is not None
        grace_start = (
            scheduled_start_at(schedule, attendance_session.opened_at)
            if attendance_session.opened_by_user_id is None
            else as_utc(attendance_session.opened_at)
        )
        grace_cutoff = grace_start + timedelta(
            minutes=attendance_session.grace_period_minutes
        )
        attendance_status = "present" if captured_at <= grace_cutoff else "late"
        record = None
        try:
            # Two concurrent deliveries can both pass the pre-check above; the
            # savepoint keeps the UNIQUE(session_id, student_id) violation from
            # aborting the audit event insert that must still commit below.
            with db.begin_nested():
                record = AttendanceRecord(
                    session_id=request.session_id,
                    student_id=request.student_id,
                    recognition_event_id=event.id,
                    recorded_by_user_id=None,
                    status=attendance_status,
                    source="face_recognition",
                    occurred_at=captured_at,
                    rule_version=attendance_session.grace_period_minutes,
                )
                db.add(record)
                db.flush()
        except IntegrityError:
            record = None
            reason = "attendance_already_recorded"
        if record is not None:
            metadata["attendance_decision"] = {
                "decision": "attendance_recorded",
                "status": attendance_status,
            }
        else:
            metadata["attendance_decision"] = {
                "decision": "no_attendance",
                "reason": reason,
            }
    else:
        metadata["attendance_decision"] = {
            "decision": "no_attendance",
            "reason": reason,
        }
    # Only the device-credential route passes principal=None. A fresh scan
    # of an existing mark may be shown on that same paired kiosk, but is
    # neither an attendance write nor a new source of identity data.
    repeat_for_kiosk = (
        principal is None
        and device.deployment_profile in {"AI_EDGE", "WEB_CAPTURE"}
        and reason == "attendance_already_recorded"
        and request_now - KIOSK_REPEAT_WINDOW < captured_at <= request_now
    )
    if repeat_for_kiosk:
        metadata[KIOSK_REPEAT_METADATA_KEY] = True
    event.quality_metadata = dict(metadata)
    flag_modified(event, "quality_metadata")
    recorded = _recorded_decision(metadata)
    if recorded or repeat_for_kiosk:
        pg_notify_display_changed(db, schedule.laboratory_id)
    db.commit()
    db.refresh(event)
    if recorded or repeat_for_kiosk:
        notify_display_changed(schedule.laboratory_id)
    return _response_for_event(db, event, replayed=False)
