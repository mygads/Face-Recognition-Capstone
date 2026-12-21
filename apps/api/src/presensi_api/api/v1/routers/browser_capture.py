"""Supervised, authenticated browser camera capture. Core owns all decisions."""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import APIRouter, Body, Depends, Request, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from presensi_api.api.errors import OPENAPI_ERROR_RESPONSES, ApiProblem
from presensi_api.api.security.dependencies import get_current_user, require_permissions
from presensi_api.api.security.kiosk_capture import (
    KioskCaptureGrant,
    get_kiosk_capture_grant,
    validate_grant,
)
from presensi_api.api.security.roles import (
    AuthenticatedUser,
    Permission,
    principal_for_user,
)
from presensi_api.api.security.scope import ensure_schedule_operate
from presensi_api.api.v1.schemas.attendance import RecognitionEventRequest
from presensi_api.api.v1.schemas.browser_capture import (
    BrowserCaptureCapabilities,
    BrowserCaptureLeaseRequest,
    BrowserCaptureLeaseResponse,
    BrowserCaptureReceipt,
    BrowserIdentityPreviewResponse,
)
from presensi_api.attendance_decision import decide_recognition_event
from presensi_api.browser_capture_service import (
    MODEL_NAME,
    approved,
    decrypt_template_rows,
    gallery_revision,
    load_gallery,
    model_version,
    request_inference,
    shared_secret,
)
from presensi_api.browser_identity_preview import (
    preview_class_names,
    scoped_preview_gallery,
)
from presensi_api.db.models import (
    AttendanceRecord,
    AttendanceSession,
    AuditLog,
    BrowserCaptureAttempt,
    BrowserCaptureLease,
    Device,
    Laboratory,
    PracticumSchedule,
    RecognitionEvent,
    SessionStudent,
    Student,
    User,
)
from presensi_api.db.session import get_db_session
from presensi_api.deployment_profile import deployment_name, require_web_profile
from presensi_api.session_lifecycle import as_utc, scheduled_end_at
from recognition_core.browser_protocol import capture_feedback, unpack_frames

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/browser-capture", tags=["browser-capture"])
Db = Annotated[Session, Depends(get_db_session)]
Operator = Annotated[
    AuthenticatedUser, Depends(require_permissions(Permission.SESSION_OPERATE))
]
CapturePrincipal = AuthenticatedUser | KioskCaptureGrant
KioskOperator = Annotated[KioskCaptureGrant, Depends(get_kiosk_capture_grant)]
MAX_KIOSK_LEASES_PER_LAB = 8
LEASE_SECONDS = 300
ATTEMPT_DEADLINE = 16.0
MIN_ATTEMPT_INTERVAL = 0.75
_ADMISSION = threading.BoundedSemaphore(8)


def _require_approved() -> None:
    require_web_profile()
    if not approved():
        raise ApiProblem(
            409,
            "web_capture_not_approved",
            "Persetujuan penggunaan kamera biometrik belum dikonfirmasi administrator.",
        )
    shared_secret()


def _scope(
    db: Session, principal: CapturePrincipal, session_id: UUID, *, running: bool
) -> tuple[AttendanceSession, PracticumSchedule]:
    session = db.get(AttendanceSession, session_id)
    schedule = (
        db.get(PracticumSchedule, session.practicum_schedule_id)
        if session is not None
        else None
    )
    if session is None or schedule is None:
        raise ApiProblem(404, "session_not_found", "Sesi tidak ditemukan.")
    if isinstance(principal, KioskCaptureGrant):
        validate_grant(db, principal)
        if schedule.laboratory_id != principal.laboratory_id:
            raise ApiProblem(404, "session_not_found", "Sesi tidak ditemukan.")
        if running:
            active = db.scalars(
                select(AttendanceSession.id)
                .join(
                    PracticumSchedule,
                    PracticumSchedule.id == AttendanceSession.practicum_schedule_id,
                )
                .where(
                    PracticumSchedule.laboratory_id == principal.laboratory_id,
                    PracticumSchedule.is_active.is_(True),
                    AttendanceSession.closed_at.is_(None),
                    AttendanceSession.status.in_(("active", "manual_override")),
                )
                .limit(2)
            ).all()
            if list(active) != [session_id]:
                raise ApiProblem(
                    409, "session_inactive", "Sesi laboratorium belum siap."
                )
    else:
        ensure_schedule_operate(db, principal, schedule)
    if running:
        lab = db.get(Laboratory, schedule.laboratory_id)
        now = datetime.now(UTC)
        if (
            session.status not in {"active", "manual_override"}
            or session.closed_at is not None
            or now >= scheduled_end_at(schedule, session.opened_at)
            or lab is None
            or not lab.is_active
        ):
            raise ApiProblem(
                409, "session_inactive", "Sesi atau laboratorium tidak aktif."
            )
    return session, schedule


def _lease(
    db: Session,
    principal: CapturePrincipal,
    lease_id: UUID,
    *,
    lock: bool = False,
    running: bool = True,
) -> BrowserCaptureLease:
    if isinstance(principal, KioskCaptureGrant):
        # All kiosk mutations take the laboratory lock before the lease.
        # A concurrent PIN change cannot race the final attendance commit.
        validate_grant(db, principal, lock=lock)
    query = select(BrowserCaptureLease).where(BrowserCaptureLease.id == lease_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    lease = db.scalar(query)
    if lease is None or (
        lease.kiosk_grant_id != principal.id or lease.actor_id is not None
        if isinstance(principal, KioskCaptureGrant)
        else lease.actor_id != principal.id or lease.kiosk_grant_id is not None
    ):
        raise ApiProblem(404, "lease_not_found", "Izin kamera tidak ditemukan.")
    _, schedule = _scope(db, principal, lease.session_id, running=running)
    if running:
        device = db.get(Device, lease.device_id)
        if lease.revoked_at is not None or as_utc(lease.expires_at) <= datetime.now(
            UTC
        ):
            raise ApiProblem(
                409, "lease_expired", "Izin kamera berakhir. Aktifkan kamera kembali."
            )
        if (
            device is None
            or not device.is_active
            or not device.camera_enabled
            or device.deployment_profile != "WEB_CAPTURE"
            or device.laboratory_id != schedule.laboratory_id
        ):
            raise ApiProblem(409, "station_inactive", "Stasiun kamera tidak aktif.")
    return lease


def _lease_response(lease: BrowserCaptureLease) -> BrowserCaptureLeaseResponse:
    return BrowserCaptureLeaseResponse(
        id=lease.id,
        station_id=lease.device_id,
        session_id=lease.session_id,
        expires_at=as_utc(lease.expires_at),
    )


def _receipt(
    db: Session, lease: BrowserCaptureLease, attempt: BrowserCaptureAttempt
) -> BrowserCaptureReceipt:
    event = db.scalar(
        select(RecognitionEvent).where(
            RecognitionEvent.event_uuid == attempt.id,
            RecognitionEvent.device_id == lease.device_id,
            RecognitionEvent.session_id == lease.session_id,
        )
    )
    if (
        event is not None
        and event.outcome == "matched"
        and event.recognized_student_id is not None
    ):
        metadata = event.quality_metadata.get("attendance_decision", {})
        if isinstance(metadata, dict):
            first = metadata.get("decision") == "attendance_recorded"
            repeat = metadata.get("reason") == "attendance_already_recorded"
            if first or repeat:
                record = db.scalar(
                    select(AttendanceRecord).where(
                        AttendanceRecord.session_id == lease.session_id,
                        AttendanceRecord.student_id == event.recognized_student_id,
                    )
                )
                student = db.get(
                    SessionStudent,
                    {
                        "session_id": lease.session_id,
                        "student_id": event.recognized_student_id,
                    },
                )
                if (
                    record is not None
                    and student is not None
                    and record.status in {"present", "late"}
                ):
                    return BrowserCaptureReceipt(
                        attempt_id=attempt.id,
                        outcome="recorded" if first else "already_recorded",
                        student_name=student.full_name_snapshot,
                        student_number=student.student_number_snapshot,
                        attendance_at=as_utc(record.occurred_at or record.recorded_at),
                        status=cast(Any, record.status),
                    )
            if metadata.get("reason") == "session_inactive":
                return BrowserCaptureReceipt(
                    attempt_id=attempt.id,
                    outcome="session_closed",
                    reason="session_inactive",
                )
        return BrowserCaptureReceipt(
            attempt_id=attempt.id, outcome="retry", reason="attendance_not_confirmed"
        )
    if attempt.state == "processing":
        if datetime.now(UTC) - as_utc(attempt.received_at) > timedelta(
            seconds=ATTEMPT_DEADLINE
        ):
            return BrowserCaptureReceipt(
                attempt_id=attempt.id, outcome="retry", reason="attempt_expired"
            )
        return BrowserCaptureReceipt(attempt_id=attempt.id, outcome="checking")
    reason = attempt.reason or "face_not_verified"
    outcome = (
        "busy"
        if reason == "inference_busy"
        else "unavailable"
        if reason
        in {
            "web_ai_unavailable",
            "web_ai_response_mismatch",
            "face_template_unavailable",
        }
        else "session_closed"
        if reason == "session_inactive"
        else "retry"
    )
    return BrowserCaptureReceipt(
        attempt_id=attempt.id, outcome=cast(Any, outcome), reason=reason
    )


@router.get("/capabilities", response_model=BrowserCaptureCapabilities)
def capabilities(
    response: Response,
    principal: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> BrowserCaptureCapabilities:
    response.headers["Cache-Control"] = "no-store"
    profile = deployment_name()
    return BrowserCaptureCapabilities(
        deployment_profile=profile,
        enabled=profile == "AI_WEB_CENTRAL"
        and approved()
        and Permission.SESSION_OPERATE in principal.permissions,
        identity_preview_enabled=profile == "AI_WEB_CENTRAL"
        and approved()
        and Permission.ENROLLMENT_MANAGE in principal.permissions,
    )


@router.post(
    "/leases",
    response_model=BrowserCaptureLeaseResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    status_code=201,
)
def create_lease(
    payload: BrowserCaptureLeaseRequest, principal: Operator, db: Db, response: Response
) -> BrowserCaptureLeaseResponse:
    return _create_lease(payload, principal, db, response)


def _create_lease(
    payload: BrowserCaptureLeaseRequest,
    principal: CapturePrincipal,
    db: Session,
    response: Response,
) -> BrowserCaptureLeaseResponse:
    _require_approved()
    kiosk = isinstance(principal, KioskCaptureGrant)
    if isinstance(principal, KioskCaptureGrant):
        validate_grant(db, principal, lock=True)
    _, schedule = _scope(db, principal, payload.session_id, running=True)
    now = datetime.now(UTC)
    if kiosk:
        # One logical kiosk device per lab, not a manually registered device
        # per browser or per PIN activation. Separate leases isolate grants.
        station_id = uuid5(
            NAMESPACE_URL, f"presensi-web-kiosk:{schedule.laboratory_id}"
        )
        existing = (
            db.scalar(
                select(func.count())
                .select_from(BrowserCaptureLease)
                .where(
                    BrowserCaptureLease.device_id == station_id,
                    BrowserCaptureLease.kiosk_grant_id != principal.id,
                    BrowserCaptureLease.revoked_at.is_(None),
                    BrowserCaptureLease.expires_at > now,
                )
            )
            or 0
        )
        if existing >= MAX_KIOSK_LEASES_PER_LAB:
            raise ApiProblem(
                409, "station_limit", "Batas kamera presensi laboratorium tercapai."
            )
        owner = BrowserCaptureLease.kiosk_grant_id == principal.id
    else:
        # Serialize issuance per staff operator; a second tab revokes the first lease.
        user = db.scalar(select(User).where(User.id == principal.id).with_for_update())
        if user is None or not user.is_active:
            raise ApiProblem(403, "operator_inactive", "Operator tidak aktif.")
        station_id = uuid5(
            NAMESPACE_URL,
            f"presensi-web-capture:{principal.id}:{schedule.laboratory_id}",
        )
        owner = BrowserCaptureLease.actor_id == principal.id
    device = db.get(Device, station_id)
    if device is None:
        device = Device(
            id=station_id,
            laboratory_id=schedule.laboratory_id,
            name=f"Browser station {str(station_id)[:8]}",
            device_type="browser_camera",
            deployment_profile="WEB_CAPTURE",
        )
        db.add(device)
        db.flush()
    if (
        device.device_type != "browser_camera"
        or device.deployment_profile != "WEB_CAPTURE"
        or device.laboratory_id != schedule.laboratory_id
        or not device.is_active
        or not device.camera_enabled
    ):
        raise ApiProblem(409, "station_inactive", "Stasiun kamera tidak aktif.")
    db.execute(
        update(BrowserCaptureLease)
        .where(
            owner,
            BrowserCaptureLease.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    # Receipts remain available for 24h; historical attendance events are not removed.
    db.execute(
        delete(BrowserCaptureLease).where(
            owner,
            BrowserCaptureLease.expires_at < now - timedelta(hours=24),
        )
    )
    lease = BrowserCaptureLease(
        id=uuid4(),
        device_id=station_id,
        actor_id=None if kiosk else principal.id,
        kiosk_grant_id=principal.id if kiosk else None,
        session_id=payload.session_id,
        expires_at=now + timedelta(seconds=LEASE_SECONDS),
    )
    device.last_seen_at = now
    device.camera_status = "online"
    db.add(lease)
    db.add(
        AuditLog(
            actor_user_id=None if kiosk else principal.id,
            action="browser_capture.kiosk_started"
            if kiosk
            else "browser_capture.started",
            entity_type="device",
            entity_id=station_id,
            before_state=None,
            after_state={
                "session_id": str(payload.session_id),
                "authorization": "lab_pin" if kiosk else "staff",
            },
        )
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return _lease_response(lease)


@router.post(
    "/leases/{lease_id}/renew",
    response_model=BrowserCaptureLeaseResponse,
    responses=OPENAPI_ERROR_RESPONSES,
)
def renew_lease(
    lease_id: UUID, principal: Operator, db: Db, response: Response
) -> BrowserCaptureLeaseResponse:
    return _renew_lease(lease_id, principal, db, response)


def _renew_lease(
    lease_id: UUID, principal: CapturePrincipal, db: Session, response: Response
) -> BrowserCaptureLeaseResponse:
    _require_approved()
    lease = _lease(db, principal, lease_id, lock=True)
    lease.expires_at = datetime.now(UTC) + timedelta(seconds=LEASE_SECONDS)
    device = db.get(Device, lease.device_id)
    assert device is not None
    device.last_seen_at = datetime.now(UTC)
    device.camera_status = "online"
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return _lease_response(lease)


@router.delete("/leases/{lease_id}", status_code=204, responses=OPENAPI_ERROR_RESPONSES)
def revoke_lease(lease_id: UUID, principal: Operator, db: Db) -> Response:
    return _revoke_lease(lease_id, principal, db)


def _revoke_lease(lease_id: UUID, principal: CapturePrincipal, db: Session) -> Response:
    require_web_profile()
    lease = _lease(db, principal, lease_id, lock=True, running=False)
    if lease.revoked_at is None:
        lease.revoked_at = datetime.now(UTC)
        db.commit()
    return Response(status_code=204)


@router.get(
    "/leases/{lease_id}/attempts/{attempt_id}",
    response_model=BrowserCaptureReceipt,
    responses=OPENAPI_ERROR_RESPONSES,
)
def receipt(
    lease_id: UUID, attempt_id: UUID, principal: Operator, db: Db, response: Response
) -> BrowserCaptureReceipt:
    return _read_receipt(lease_id, attempt_id, principal, db, response)


def _read_receipt(
    lease_id: UUID,
    attempt_id: UUID,
    principal: CapturePrincipal,
    db: Session,
    response: Response,
) -> BrowserCaptureReceipt:
    require_web_profile()
    lease = _lease(db, principal, lease_id, running=False)
    attempt = db.get(BrowserCaptureAttempt, attempt_id)
    if attempt is None or attempt.lease_id != lease.id:
        raise ApiProblem(404, "attempt_not_found", "Hasil belum tersedia.")
    response.headers["Cache-Control"] = "no-store"
    return _receipt(db, lease, attempt)


def _fail_attempt(
    db: Session, lease_id: UUID, attempt_id: UUID, reason: str
) -> BrowserCaptureReceipt:
    db.rollback()
    lease = db.scalar(
        select(BrowserCaptureLease)
        .where(BrowserCaptureLease.id == lease_id)
        .with_for_update()
    )
    attempt = db.get(BrowserCaptureAttempt, attempt_id)
    if lease is None or attempt is None or attempt.lease_id != lease_id:
        raise ApiProblem(409, "attempt_expired", "Percobaan kamera sudah berakhir.")
    if attempt.state == "processing":
        attempt.state = "failed"
        attempt.reason = reason
    if lease.active_attempt_id == attempt_id:
        lease.active_attempt_id = None
    db.commit()
    return _receipt(db, lease, attempt)


def _process_attempt(
    db: Session,
    principal: CapturePrincipal,
    lease_id: UUID,
    attempt_id: UUID,
    frames: tuple[bytes, ...],
) -> BrowserCaptureReceipt:
    lease = _lease(db, principal, lease_id, lock=True)
    existing = db.get(BrowserCaptureAttempt, attempt_id)
    if existing is not None:
        if existing.lease_id != lease_id:
            raise ApiProblem(409, "attempt_id_reused", "ID percobaan telah digunakan.")
        return _receipt(db, lease, existing)
    now = datetime.now(UTC)
    if lease.started_at is not None:
        elapsed = (now - as_utc(lease.started_at)).total_seconds()
        if (
            lease.active_attempt_id is not None and elapsed < ATTEMPT_DEADLINE
        ) or elapsed < MIN_ATTEMPT_INTERVAL:
            return BrowserCaptureReceipt(
                attempt_id=attempt_id, outcome="busy", reason="station_busy"
            )
        if lease.active_attempt_id is not None:
            stale = db.get(BrowserCaptureAttempt, lease.active_attempt_id)
            if stale is not None and stale.state == "processing":
                stale.state, stale.reason = "failed", "attempt_expired"
    version = model_version()
    revision = gallery_revision(db, lease.session_id, version)
    station_id, session_id = lease.device_id, lease.session_id
    token_version = None
    if isinstance(principal, AuthenticatedUser):
        actor = db.get(User, principal.id)
        if actor is None or not actor.is_active:
            raise ApiProblem(403, "operator_inactive", "Operator tidak aktif.")
        token_version = actor.auth_token_version
    lease.active_attempt_id, lease.started_at = attempt_id, now
    db.add(
        BrowserCaptureAttempt(
            id=attempt_id, lease_id=lease_id, received_at=now, state="processing"
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ApiProblem(
            409, "attempt_id_reused", "ID percobaan telah digunakan."
        ) from exc

    def templates_loader() -> list[dict[str, Any]]:
        try:
            return load_gallery(db, session_id, version, revision)
        finally:
            # Do not hold a DB checkout or row lock during inference.
            db.rollback()

    try:
        result = request_inference(
            station_id=station_id,
            session_id=session_id,
            attempt_id=attempt_id,
            revision=revision,
            version=version,
            frames=frames,
            templates_loader=templates_loader,
        )
        db.expire_all()
        current: CapturePrincipal = principal
        if isinstance(principal, AuthenticatedUser):
            actor = db.scalar(
                select(User).where(User.id == principal.id).with_for_update()
            )
            if (
                actor is None
                or not actor.is_active
                or actor.must_change_password
                or actor.auth_token_version != token_version
            ):
                raise ApiProblem(
                    403, "operator_inactive", "Izin operator telah berubah."
                )
            current = principal_for_user(db, actor)
            if Permission.SESSION_OPERATE not in current.permissions:
                raise ApiProblem(
                    403, "operator_inactive", "Izin operator telah berubah."
                )
        # Revalidate PIN/expiry or staff authorization and lock before commit.
        lease = _lease(db, current, lease_id, lock=True)
        attempt = db.get(BrowserCaptureAttempt, attempt_id)
        if (
            lease.active_attempt_id != attempt_id
            or attempt is None
            or attempt.state != "processing"
            or datetime.now(UTC) - now > timedelta(seconds=ATTEMPT_DEADLINE)
        ):
            raise ApiProblem(409, "attempt_expired", "Percobaan kamera sudah berakhir.")
        _require_approved()
        if gallery_revision(db, session_id, version, lock=True) != revision:
            raise ApiProblem(
                409, "gallery_changed", "Galeri berubah. Ulangi pemindaian."
            )
        device = db.scalar(
            select(Device)
            .where(Device.id == station_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            device is None
            or not device.is_active
            or not device.camera_enabled
            or device.deployment_profile != "WEB_CAPTURE"
        ):
            raise ApiProblem(409, "station_inactive", "Stasiun kamera tidak aktif.")
        device.last_seen_at = datetime.now(UTC)
        device.camera_status = "online"
        attempt.state = "finished"
        attempt.reason = (
            capture_feedback(result.reason) if not result.accepted else None
        )
        lease.active_attempt_id = None
        if result.accepted:
            assert (
                result.student_id is not None
                and result.confidence is not None
                and result.liveness_score is not None
            )
            # Trusted server-only result, never a browser-provided verdict.
            event = RecognitionEventRequest(
                event_id=attempt_id,
                device_id=station_id,
                session_id=session_id,
                student_id=result.student_id,
                outcome="matched",
                confidence=Decimal(str(round(result.confidence, 6))),
                margin=Decimal(str(round(result.margin or 0, 6))),
                liveness_passed=True,
                liveness_score=Decimal(str(round(result.liveness_score, 6))),
                occurred_at=now,
                model_name=MODEL_NAME,
                model_version=version,
            )
            decide_recognition_event(db, event, None)
        else:
            db.commit()
        return _receipt(db, lease, attempt)
    except ApiProblem as exc:
        return _fail_attempt(db, lease_id, attempt_id, exc.code)
    except Exception as exc:
        logger.warning("Browser inference/commit failed: %s", type(exc).__name__)
        # If a commit succeeded but response creation failed, receipt reads the
        # committed event rather than issuing a second attendance write.
        return _fail_attempt(db, lease_id, attempt_id, "web_ai_unavailable")


@router.post(
    "/leases/{lease_id}/attempts/{attempt_id}",
    response_model=BrowserCaptureReceipt,
    responses=OPENAPI_ERROR_RESPONSES,
)
def submit_attempt(
    lease_id: UUID,
    attempt_id: UUID,
    request: Request,
    response: Response,
    principal: Operator,
    db: Db,
    body: Annotated[bytes, Body(media_type="application/octet-stream")],
) -> BrowserCaptureReceipt:
    return _submit_attempt(lease_id, attempt_id, request, response, principal, db, body)


def _submit_attempt(
    lease_id: UUID,
    attempt_id: UUID,
    request: Request,
    response: Response,
    principal: CapturePrincipal,
    db: Session,
    body: bytes,
) -> BrowserCaptureReceipt:
    _require_approved()
    response.headers["Cache-Control"] = "no-store"
    if (
        request.headers.get("content-type", "").split(";", 1)[0]
        != "application/octet-stream"
    ):
        raise ApiProblem(415, "binary_burst_required", "Kirim burst JPEG biner.")
    # Validate scope before revealing service admission and before AI work.
    _lease(db, principal, lease_id)
    if not _ADMISSION.acquire(blocking=False):
        return BrowserCaptureReceipt(
            attempt_id=attempt_id, outcome="busy", reason="inference_busy"
        )
    try:
        try:
            frames = unpack_frames(body)
        except ValueError as exc:
            raise ApiProblem(422, "invalid_burst", "Burst gambar tidak valid.") from exc
        return _process_attempt(db, principal, lease_id, attempt_id, frames)
    finally:
        _ADMISSION.release()


@router.get(
    "/kiosk/capabilities",
    response_model=BrowserCaptureCapabilities,
    responses=OPENAPI_ERROR_RESPONSES,
)
def kiosk_capabilities(
    principal: KioskOperator, response: Response
) -> BrowserCaptureCapabilities:
    response.headers["Cache-Control"] = "no-store"
    return BrowserCaptureCapabilities(
        deployment_profile="AI_WEB_CENTRAL", enabled=approved()
    )


@router.post(
    "/kiosk/leases",
    response_model=BrowserCaptureLeaseResponse,
    status_code=201,
    responses=OPENAPI_ERROR_RESPONSES,
)
def create_kiosk_lease(
    payload: BrowserCaptureLeaseRequest,
    principal: KioskOperator,
    db: Db,
    response: Response,
) -> BrowserCaptureLeaseResponse:
    return _create_lease(payload, principal, db, response)


@router.post(
    "/kiosk/leases/{lease_id}/renew",
    response_model=BrowserCaptureLeaseResponse,
    responses=OPENAPI_ERROR_RESPONSES,
)
def renew_kiosk_lease(
    lease_id: UUID, principal: KioskOperator, db: Db, response: Response
) -> BrowserCaptureLeaseResponse:
    return _renew_lease(lease_id, principal, db, response)


@router.delete(
    "/kiosk/leases/{lease_id}", status_code=204, responses=OPENAPI_ERROR_RESPONSES
)
def revoke_kiosk_lease(lease_id: UUID, principal: KioskOperator, db: Db) -> Response:
    return _revoke_lease(lease_id, principal, db)


@router.get(
    "/kiosk/leases/{lease_id}/attempts/{attempt_id}",
    response_model=BrowserCaptureReceipt,
    responses=OPENAPI_ERROR_RESPONSES,
)
def kiosk_receipt(
    lease_id: UUID,
    attempt_id: UUID,
    principal: KioskOperator,
    db: Db,
    response: Response,
) -> BrowserCaptureReceipt:
    return _read_receipt(lease_id, attempt_id, principal, db, response)


@router.post(
    "/kiosk/leases/{lease_id}/attempts/{attempt_id}",
    response_model=BrowserCaptureReceipt,
    responses=OPENAPI_ERROR_RESPONSES,
)
def submit_kiosk_attempt(
    lease_id: UUID,
    attempt_id: UUID,
    request: Request,
    response: Response,
    principal: KioskOperator,
    db: Db,
    body: Annotated[bytes, Body(media_type="application/octet-stream")],
) -> BrowserCaptureReceipt:
    return _submit_attempt(lease_id, attempt_id, request, response, principal, db, body)


@router.post(
    "/identity-preview",
    response_model=BrowserIdentityPreviewResponse,
    responses=OPENAPI_ERROR_RESPONSES,
)
def identity_preview(
    request: Request,
    response: Response,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.ENROLLMENT_MANAGE))
    ],
    db: Db,
    body: Annotated[bytes, Body(media_type="application/octet-stream")],
    supervised: bool = False,
) -> BrowserIdentityPreviewResponse:
    # Same approval and liveness gate as attendance. A display PIN is not authorization.
    _require_approved()
    response.headers["Cache-Control"] = "no-store"
    if not supervised:
        raise ApiProblem(422, "supervision_required", "Konfirmasi pengawasan petugas.")
    if (
        request.headers.get("content-type", "").split(";", 1)[0]
        != "application/octet-stream"
    ):
        raise ApiProblem(415, "binary_burst_required", "Kirim burst JPEG biner.")
    limiter = request.app.state.request_rate_limiter
    key = f"identity-preview:{principal.id}"
    limit = request.app.state.identity_previews_per_minute
    wait = limiter.reserve(key, limit=limit)
    if wait:
        raise ApiProblem(
            429,
            "preview_rate_limit",
            f"Kamera tetap aktif. Pemeriksaan berikutnya tersedia dalam {wait} detik.",
            headers={"Retry-After": str(wait), "Cache-Control": "no-store"},
        )
    response.headers["X-Preview-Interval"] = str(
        limiter.pacing_seconds(key, limit=limit)
    )
    if not _ADMISSION.acquire(blocking=False):
        return BrowserIdentityPreviewResponse(outcome="busy")
    try:
        try:
            frames = unpack_frames(body)
        except ValueError as exc:
            raise ApiProblem(422, "invalid_burst", "Burst gambar tidak valid.") from exc
        version = model_version()
        actor = db.get(User, principal.id)
        if actor is None or not actor.is_active or actor.must_change_password:
            raise ApiProblem(403, "operator_inactive", "Operator tidak aktif.")
        token_version = actor.auth_token_version
        revision = scoped_preview_gallery(db, principal, version).revision
        preview_id = uuid5(NAMESPACE_URL, f"presensi-identity-preview:{principal.id}")
        db.rollback()

        def templates_loader() -> list[dict[str, Any]]:
            try:
                gallery = scoped_preview_gallery(db, principal, version)
                if gallery.revision != revision:
                    raise ApiProblem(
                        409, "gallery_changed", "Galeri berubah. Coba lagi."
                    )
                return decrypt_template_rows(gallery.templates)
            finally:
                db.rollback()

        result = request_inference(
            station_id=preview_id,
            session_id=preview_id,
            attempt_id=uuid4(),
            revision=revision,
            version=version,
            frames=frames,
            templates_loader=templates_loader,
        )
        db.expire_all()
        actor = db.get(User, principal.id)
        if (
            actor is None
            or not actor.is_active
            or actor.must_change_password
            or actor.auth_token_version != token_version
        ):
            raise ApiProblem(403, "operator_inactive", "Izin operator telah berubah.")
        current = principal_for_user(db, actor)
        if Permission.ENROLLMENT_MANAGE not in current.permissions:
            raise ApiProblem(403, "operator_inactive", "Izin operator telah berubah.")
        _require_approved()
        gallery = scoped_preview_gallery(db, current, version)
        if gallery.revision != revision:
            raise ApiProblem(409, "gallery_changed", "Galeri berubah. Coba lagi.")
        if not result.accepted or result.student_id is None:
            return BrowserIdentityPreviewResponse(
                outcome="retry", reason=capture_feedback(result.reason)
            )
        if not any(row.student_id == result.student_id for row in gallery.templates):
            raise ApiProblem(409, "preview_scope_changed", "Identitas di luar cakupan.")
        student = db.get(Student, result.student_id)
        names = preview_class_names(db, gallery, result.student_id)
        if student is None or not student.is_active or not names:
            raise ApiProblem(409, "preview_scope_changed", "Identitas di luar cakupan.")
        return BrowserIdentityPreviewResponse(
            outcome="verified",
            student_name=student.full_name,
            student_number=student.student_number,
            class_names=names,
        )
    finally:
        try:
            db.rollback()
        finally:
            _ADMISSION.release()
