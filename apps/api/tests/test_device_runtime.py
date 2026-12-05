from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from time import sleep as _sleep
from typing import Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.device_credentials import hash_device_credential
from presensi_api.api.security.request_rate_limit import SlidingWindowRateLimiter
from presensi_api.api.security.roles import AuthenticatedUser, Permission, RoleCode
from presensi_api.biometric_crypto import FaceTemplateKeyring
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AttendanceRecord,
    AttendanceSession,
    AuditLog,
    ClassStudent,
    Device,
    FaceTemplate,
    Laboratory,
    PracticumSchedule,
    RecognitionEvent,
    SchoolClass,
    SessionStudent,
    Student,
    User,
)
from presensi_api.db.session import get_db_session
from presensi_api.device_health import device_health_status
from presensi_api.main import app
from presensi_api.retention import apply_recognition_event_retention
from presensi_api.session_lifecycle import as_utc, scheduled_end_at

DEVICE_ID = UUID("91d79367-8f2a-479e-8ae2-b820f7a0e6f8")
OTHER_DEVICE_ID = UUID("b9773dfd-653e-457c-a9ce-55a818663aed")
SESSION_ID = UUID("66ce7510-7b21-43ea-ac92-9cefd1cdb785")
STUDENT_ID = UUID("53385b60-3765-49ee-8cd1-c5933da53507")
LAB_ID = UUID("0bcdbd9c-6328-4e39-8158-e0bb85e54210")
TOKEN = "t" + secrets.token_urlsafe(48)
MODEL_NAME = "opencv-zoo-sface"
MODEL_VERSION = "synthetic-v1"


def _safe_runtime_clock(now: datetime) -> tuple[str, datetime]:
    """Keep live-clock synthetic schedules away from the local-day boundary."""
    for timezone_name in ("Asia/Jakarta", "UTC"):
        local_now = now.astimezone(ZoneInfo(timezone_name))
        if time(1, 0) <= local_now.time() <= time(22, 0):
            return timezone_name, local_now
    raise AssertionError("No safe fixture time zone")


@pytest.mark.parametrize("utc_hour", [0, 16, 17, 18, 23])
@pytest.mark.parametrize("minute", [0, 1, 58, 59])
def test_runtime_fixture_session_does_not_expire_at_midnight(
    utc_hour: int, minute: int
) -> None:
    now = datetime(2026, 12, 4, utc_hour, minute, tzinfo=UTC)
    timezone_name, local_now = _safe_runtime_clock(now)
    opened_at = now - timedelta(minutes=2)
    schedule = PracticumSchedule(
        timezone_name=timezone_name, start_time=time(0, 1), end_time=time(23, 59)
    )
    assert opened_at.astimezone(ZoneInfo(timezone_name)).date() == local_now.date()
    assert scheduled_end_at(schedule, opened_at) > now + timedelta(hours=1)


@pytest.fixture
def runtime_database(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Generator[tuple[sessionmaker[Session], dict[str, Any]], None, None]:
    monkeypatch.setenv(
        "PRESENSI_FACE_TEMPLATE_KEYS",
        json.dumps({"test-v1": base64.b64encode(b"d" * 32).decode("ascii")}),
    )
    monkeypatch.setenv("PRESENSI_FACE_TEMPLATE_ACTIVE_KEY_ID", "test-v1")
    namespace_engine = None
    schema = f"device_runtime_{uuid4().hex}"
    if getattr(request, "param", None) == "postgresql":
        url = os.getenv("PRESENSI_TEST_ENROLLMENT_POSTGRES_URL")
        if not url:
            pytest.skip("Disposable PostgreSQL test URL was not configured")
        namespace_engine = create_engine(url)
        with namespace_engine.begin() as conn:
            conn.execute(CreateSchema(schema))
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    else:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_db
    app.state.request_rate_limiter = SlidingWindowRateLimiter()
    now = datetime.now(UTC)
    timezone_name, local_now = _safe_runtime_clock(now)
    start = time(0, 1)
    end = time(23, 59)
    opened_at = now - timedelta(minutes=2)
    teacher = User(
        id=uuid4(),
        email="teacher@example.test",
        full_name="Synthetic Teacher",
        password_hash="unused-test-hash",
    )
    school_class = SchoolClass(
        id=uuid4(),
        code="X-RUNTIME",
        name="Runtime Class",
        grade=10,
        academic_year="2026-2027",
    )
    laboratory = Laboratory(id=LAB_ID, code="LAB-RUNTIME", name="Runtime Lab")
    student = Student(
        id=STUDENT_ID,
        student_number="STUDENT-RUNTIME",
        full_name="Synthetic Runtime Student",
    )
    device = Device(
        id=DEVICE_ID,
        laboratory_id=LAB_ID,
        name="Runtime Edge",
        device_type="edge_pc",
        deployment_profile="AI_EDGE",
        credential_hash=hash_device_credential(TOKEN),
        credential_expires_at=now + timedelta(days=90),
    )
    schedule = PracticumSchedule(
        id=uuid4(),
        class_id=school_class.id,
        laboratory_id=LAB_ID,
        teacher_user_id=teacher.id,
        subject="Synthetic Practicum",
        weekday=local_now.weekday(),
        start_time=start,
        end_time=end,
        timezone_name=timezone_name,
        effective_from=local_now.date() - timedelta(days=1),
    )
    attendance_session = AttendanceSession(
        id=SESSION_ID,
        practicum_schedule_id=schedule.id,
        opened_by_user_id=teacher.id,
        status="active",
        opened_at=opened_at,
        grace_period_minutes=15,
    )
    with factory.begin() as session:
        session.add_all([teacher, school_class, laboratory, student])
        session.flush()
        session.add_all([device, schedule])
        session.flush()
        session.add_all(
            [
                ClassStudent(class_id=school_class.id, student_id=student.id),
                attendance_session,
            ]
        )
        session.flush()
        session.add(
            SessionStudent(
                session_id=SESSION_ID,
                student_id=STUDENT_ID,
                student_number_snapshot=student.student_number,
                full_name_snapshot=student.full_name,
                snapshot_taken_at=opened_at,
            )
        )
        session.flush()
        keyring = FaceTemplateKeyring.from_environment()
        for vector in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)):
            template_id = uuid4()
            encrypted = keyring.encrypt(
                vector,
                template_id=template_id,
                student_id=STUDENT_ID,
                model_name=MODEL_NAME,
                model_version=MODEL_VERSION,
            )
            session.add(
                FaceTemplate(
                    id=template_id,
                    student_id=STUDENT_ID,
                    model_name=MODEL_NAME,
                    model_version=MODEL_VERSION,
                    embedding_ciphertext=encrypted.ciphertext,
                    encryption_key_id=encrypted.key_id,
                    embedding_dimension=encrypted.dimension,
                    quality_metadata={"score": 0.95},
                )
            )

    try:
        yield factory, {"now": now, "expires": now + timedelta(days=90)}
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        if namespace_engine is not None:
            with namespace_engine.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
            namespace_engine.dispose()


def _headers(device_id: UUID = DEVICE_ID, token: str = TOKEN) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-Device-ID": str(device_id),
    }


def _request(
    method: str,
    path: str,
    *,
    device_id: UUID = DEVICE_ID,
    token: str = TOKEN,
    json_body: dict[str, object] | None = None,
    operator_token: str | None = None,
) -> httpx.Response:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.request(
                method,
                path,
                headers={
                    **_headers(device_id, token),
                    **(
                        {"X-Presensi-Operator-Token": operator_token}
                        if operator_token
                        else {}
                    ),
                },
                json=json_body,
            )

    return asyncio.run(send())


def test_device_discovery_and_gallery_are_scoped_and_decrypted_on_demand(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    sessions = _request("GET", f"/api/v1/devices/{DEVICE_ID}/active-sessions")
    assert sessions.status_code == 200
    assert len(sessions.json()) == 1
    assert sessions.json()[0]["session_id"] == str(SESSION_ID)

    gallery = _request(
        "GET",
        f"/api/v1/devices/{DEVICE_ID}/active-session-cache"
        f"?session_id={SESSION_ID}&model_name={MODEL_NAME}&model_version={MODEL_VERSION}",
    )

    assert gallery.status_code == 200, gallery.text
    payload = gallery.json()
    assert payload["roster"][0]["student_id"] == str(STUDENT_ID)
    assert len(payload["roster"][0]["templates"]) == 2
    assert payload["roster"][0]["templates"][0]["normalized"] is True
    assert payload["expires_at"] <= payload["session_ends_at"]
    assert "embedding_ciphertext" not in gallery.text
    assert "ciphertext" not in gallery.text

    wrong_device = _request(
        "GET",
        f"/api/v1/devices/{OTHER_DEVICE_ID}/active-sessions",
    )
    assert wrong_device.status_code == 403


def test_session_gallery_version_is_stable_until_content_changes(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    """generated_at must not advance on every poll: edge agents skip gallery
    rebuilds while the version is unchanged."""
    factory, _ids = runtime_database

    def fetch_version() -> str:
        gallery = _request(
            "GET",
            f"/api/v1/devices/{DEVICE_ID}/active-session-cache"
            f"?session_id={SESSION_ID}&model_name={MODEL_NAME}"
            f"&model_version={MODEL_VERSION}",
        )
        assert gallery.status_code == 200, gallery.text
        return str(gallery.json()["generated_at"])

    first = fetch_version()
    assert fetch_version() == first

    # SQLite timestamps resolve to whole seconds, so cross a second boundary
    # before mutating to observe the version advance deterministically.
    _sleep(1.1)
    with factory.begin() as session:
        session.execute(
            update(AttendanceSession)
            .where(AttendanceSession.id == SESSION_ID)
            .values(grace_period_minutes=20)
        )
    assert fetch_version() > first


def test_session_gallery_supports_conditional_refresh_with_304(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    """Polling with the cached version returns 304 without roster work."""
    factory, _ids = runtime_database

    def fetch(
        known: str | None = None,
    ) -> httpx.Response:
        params = (
            f"?session_id={SESSION_ID}&model_name={MODEL_NAME}"
            f"&model_version={MODEL_VERSION}"
        )
        if known is not None:
            from urllib.parse import quote

            params += f"&known_generated_at={quote(known, safe='')}"
        return _request(
            "GET", f"/api/v1/devices/{DEVICE_ID}/active-session-cache{params}"
        )

    first = fetch()
    assert first.status_code == 200, first.text
    version = first.json()["generated_at"]

    not_modified = fetch(version)
    assert not_modified.status_code == 304
    assert not_modified.content == b""

    _sleep(1.1)
    with factory.begin() as session:
        session.execute(
            update(AttendanceSession)
            .where(AttendanceSession.id == SESSION_ID)
            .values(grace_period_minutes=25)
        )
    changed = fetch(version)
    assert changed.status_code == 200
    assert changed.json()["generated_at"] > version


def _gallery_url(known: str | None = None) -> str:
    from urllib.parse import quote

    params = (
        f"?session_id={SESSION_ID}&model_name={MODEL_NAME}"
        f"&model_version={MODEL_VERSION}"
    )
    if known is not None:
        params += f"&known_generated_at={quote(known, safe='')}"
    return f"/api/v1/devices/{DEVICE_ID}/active-session-cache{params}"


def test_session_gallery_revocation_advances_version_instead_of_304(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    """Revoking a template must advance generated_at, never hide behind 304.

    Revocation bumps ``FaceTemplate.updated_at`` via ``onupdate``; the
    version query deliberately includes revoked rows so the edge refetches
    and drops the revoked template instead of keeps recognizing it.
    """
    factory, _ids = runtime_database
    first = _request("GET", _gallery_url())
    assert first.status_code == 200, first.text
    version = str(first.json()["generated_at"])

    # SQLite timestamps resolve to whole seconds, so cross a second boundary
    # before revoking to observe the version advance deterministically.
    _sleep(1.1)
    with factory.begin() as session:
        template = session.scalars(
            select(FaceTemplate).where(FaceTemplate.student_id == STUDENT_ID)
        ).first()
        assert template is not None
        template.revoked_at = datetime.now(UTC)
        template.embedding_ciphertext = None
        template.encryption_key_id = None
        template.embedding_dimension = None

    changed = _request("GET", _gallery_url(version))
    assert changed.status_code == 200, changed.text
    assert changed.json()["generated_at"] > version
    roster = changed.json()["roster"]
    assert len(roster) == 1
    assert len(roster[0]["templates"]) == 1


def test_session_gallery_304_skips_roster_join_and_decryption(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 304 short-circuit must run before roster join + keyring decrypt.

    If the roster work still executed on the 304 path, making it explode
    would break the poll. A cheap 304 keeps every gallery poll at three
    scalar queries instead of a join plus per-template decryption.
    """
    from presensi_api.api.v1.routers import device_runtime

    _factory, _ids = runtime_database
    first = _request("GET", _gallery_url())
    assert first.status_code == 200, first.text
    version = str(first.json()["generated_at"])

    def explode(
        rows: object,
        **_kwargs: object,
    ) -> tuple[list[object], int]:
        raise AssertionError("roster work must not run on the 304 path")

    monkeypatch.setattr(device_runtime, "_template_roster", explode)
    not_modified = _request("GET", _gallery_url(version))
    assert not_modified.status_code == 304
    assert not_modified.content == b""


def test_preview_gallery_is_lab_and_schedule_scoped_without_an_active_session(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from presensi_api.api.v1.routers import device_runtime

    fixed_now = datetime(2026, 10, 5, 2, 5, tzinfo=UTC)  # Monday 09:05 Jakarta.

    monkeypatch.setattr(device_runtime, "_preview_now", lambda: fixed_now)
    factory, _time_data = runtime_database
    with factory.begin() as session:
        schedule = session.scalars(select(PracticumSchedule)).one()
        schedule.weekday = 0
        schedule.timezone_name = "Asia/Jakarta"
        schedule.start_time = time(9, 0)
        schedule.end_time = time(11, 0)
        schedule.effective_from = fixed_now.astimezone(ZoneInfo("Asia/Jakarta")).date()
        attendance_session = session.get(AttendanceSession, SESSION_ID)
        assert attendance_session is not None
        attendance_session.opened_at = fixed_now

    active = _request(
        "GET",
        f"/api/v1/devices/{DEVICE_ID}/preview-gallery"
        f"?model_name={MODEL_NAME}&model_version={MODEL_VERSION}",
    )
    assert active.status_code == 409
    assert active.json()["error"]["code"] == "preview_gallery_session_active"

    with factory.begin() as session:
        attendance_session = session.get(AttendanceSession, SESSION_ID)
        assert attendance_session is not None
        attendance_session.status = "closed"

    preview = _request(
        "GET",
        f"/api/v1/devices/{DEVICE_ID}/preview-gallery"
        f"?model_name={MODEL_NAME}&model_version={MODEL_VERSION}",
    )
    assert preview.status_code == 200, preview.text
    payload = preview.json()
    assert payload["roster"][0]["student_id"] == str(STUDENT_ID)
    assert payload["roster"][0]["class_names"] == ["Runtime Class"]
    assert len(payload["roster"][0]["templates"]) == 2
    assert "embedding_ciphertext" not in preview.text
    assert "ciphertext" not in preview.text


def test_paused_camera_rejects_cache_and_attendance_submission(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    factory, _time_data = runtime_database
    with factory.begin() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        device.camera_enabled = False

    cache = _request(
        "GET",
        f"/api/v1/devices/{DEVICE_ID}/active-session-cache"
        f"?session_id={SESSION_ID}&model_name={MODEL_NAME}&model_version={MODEL_VERSION}",
    )
    assert cache.status_code == 409
    assert cache.json()["error"]["code"] == "device_camera_disabled"

    event_id = uuid4()
    event_response = _request(
        "POST",
        f"/api/v1/devices/{DEVICE_ID}/recognition-events",
        json_body={
            "event_id": str(event_id),
            "device_id": str(DEVICE_ID),
            "session_id": str(SESSION_ID),
            "student_id": str(STUDENT_ID),
            "outcome": "matched",
            "similarity": 0.93,
            "occurred_at": datetime.now(UTC).isoformat(),
            "model_name": MODEL_NAME,
            "model_version": MODEL_VERSION,
        },
    )
    assert event_response.status_code == 200, event_response.text
    assert event_response.json()["decision"] == "no_attendance"
    assert event_response.json()["reason"] == "device_camera_disabled"
    with factory() as session:
        assert (
            session.scalar(
                select(RecognitionEvent).where(RecognitionEvent.event_uuid == event_id)
            )
            is not None
        )
        assert (
            session.scalar(
                select(AttendanceRecord).where(
                    AttendanceRecord.session_id == SESSION_ID
                )
            )
            is None
        )


def test_device_authentication_rejects_missing_or_unknown_credentials(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    async def send_without_credentials() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.get(
                f"/api/v1/devices/{DEVICE_ID}/active-sessions",
                headers={"X-Device-ID": str(DEVICE_ID)},
            )

    missing = asyncio.run(send_without_credentials())
    invalid = _request(
        "GET",
        f"/api/v1/devices/{DEVICE_ID}/active-sessions",
        token="wrong-device-token",
    )
    assert missing.status_code == 401
    assert invalid.status_code == 401


def test_device_runtime_requests_are_rate_limited_per_registered_device(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app.state, "device_requests_per_minute", 1)

    first = _request("GET", f"/api/v1/devices/{DEVICE_ID}/active-sessions")
    second = _request("GET", f"/api/v1/devices/{DEVICE_ID}/active-sessions")

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "device_rate_limit_exceeded"


def test_credential_renewal_returns_new_secret_and_accepts_short_overlap(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    response = _request("POST", f"/api/v1/devices/{DEVICE_ID}/credentials/renew")

    assert response.status_code == 200, response.text
    new_token = response.json()["token"]
    assert new_token != TOKEN
    assert response.json()["previous_token_valid_until"] is not None
    assert (
        _request(
            "GET",
            f"/api/v1/devices/{DEVICE_ID}/active-sessions",
            token=TOKEN,
        ).status_code
        == 200
    )
    assert (
        _request(
            "GET",
            f"/api/v1/devices/{DEVICE_ID}/active-sessions",
            token=new_token,
        ).status_code
        == 200
    )
    with runtime_database[0]() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        assert device.credential_hash == hash_device_credential(new_token)
        assert device.credential_hash != new_token
        renewal_audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "device.credential_renewed")
        )
        assert renewal_audit is not None
        audit_text = json.dumps(renewal_audit.after_state)
        assert "token" not in audit_text.lower()
        assert new_token not in audit_text


def test_device_event_uses_shared_attendance_decision_and_is_idempotent(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    event_id = uuid4()
    payload: dict[str, object] = {
        "event_id": str(event_id),
        "device_id": str(DEVICE_ID),
        "session_id": str(SESSION_ID),
        "student_id": str(STUDENT_ID),
        "outcome": "matched",
        "similarity": 0.93,
        "occurred_at": datetime.now(UTC).isoformat(),
        "model_name": MODEL_NAME,
        "model_version": MODEL_VERSION,
    }

    first = _request(
        "POST",
        f"/api/v1/devices/{DEVICE_ID}/recognition-events",
        json_body=payload,
    )
    retry = _request(
        "POST",
        f"/api/v1/devices/{DEVICE_ID}/recognition-events",
        json_body=payload,
    )

    assert first.status_code == 200, first.text
    assert first.json()["decision"] == "attendance_recorded"
    assert retry.status_code == 200
    assert retry.json()["replayed"] is True
    with runtime_database[0]() as session:
        records = session.scalars(
            select(AttendanceRecord).where(
                AttendanceRecord.session_id == SESSION_ID,
                AttendanceRecord.student_id == STUDENT_ID,
            )
        ).all()
        assert len(records) == 1


def test_event_retention_deletes_unlinked_events_and_redacts_attendance_events(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    factory, _time_data = runtime_database
    now = datetime.now(UTC)
    linked_event_id = uuid4()
    unlinked_event_id = uuid4()
    with factory.begin() as session:
        linked_event = RecognitionEvent(
            id=linked_event_id,
            event_uuid=uuid4(),
            session_id=SESSION_ID,
            device_id=DEVICE_ID,
            recognized_student_id=STUDENT_ID,
            created_at=now - timedelta(days=100),
            occurred_at=now - timedelta(days=100),
            outcome="matched",
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
            confidence=Decimal("0.98"),
            similarity=Decimal("0.98"),
            margin=Decimal("0.25"),
            quality_metadata={
                "idempotency_fingerprint": "synthetic-private-fingerprint",
                "reported_student_id": str(STUDENT_ID),
                "liveness_score": 0.99,
            },
        )
        session.add(linked_event)
        session.flush()
        session.add(
            AttendanceRecord(
                session_id=SESSION_ID,
                student_id=STUDENT_ID,
                recognition_event_id=linked_event.id,
                status="present",
                source="face_recognition",
            )
        )
        session.add(
            RecognitionEvent(
                id=unlinked_event_id,
                event_uuid=uuid4(),
                session_id=SESSION_ID,
                device_id=DEVICE_ID,
                recognized_student_id=None,
                created_at=now - timedelta(days=100),
                occurred_at=now - timedelta(days=100),
                outcome="ambiguous",
                model_name=MODEL_NAME,
                model_version=MODEL_VERSION,
                confidence=None,
                similarity=None,
                margin=None,
                quality_metadata={"liveness_score": 0.12},
            )
        )

    with factory() as session:
        result = apply_recognition_event_retention(
            session,
            retention_days=90,
            now=now,
        )

    assert result.deleted_events == 1
    assert result.redacted_events == 1
    with factory() as session:
        redacted = session.get(RecognitionEvent, linked_event_id)
        assert redacted is not None
        assert redacted.outcome == "redacted"
        assert redacted.recognized_student_id is None
        assert redacted.confidence is None
        assert redacted.similarity is None
        assert redacted.margin is None
        assert redacted.quality_metadata == {"retention_redacted": True}
        assert session.get(RecognitionEvent, unlinked_event_id) is None
        attendance = session.scalar(
            select(AttendanceRecord).where(
                AttendanceRecord.recognition_event_id == linked_event_id
            )
        )
        assert attendance is not None
        assert attendance.student_id == STUDENT_ID
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "recognition_events.retention_applied"
            )
        )
        assert audit is not None
        assert audit.after_state == {
            "retention_days": 90,
            "deleted_events": 1,
            "redacted_events": 1,
        }


def test_manual_override_session_stays_discoverable_to_devices(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    factory, _time_data = runtime_database
    with factory.begin() as session:
        attendance_session = session.get(AttendanceSession, SESSION_ID)
        assert attendance_session is not None
        attendance_session.status = "manual_override"

    sessions = _request("GET", f"/api/v1/devices/{DEVICE_ID}/active-sessions")
    assert sessions.status_code == 200
    assert [item["session_id"] for item in sessions.json()] == [str(SESSION_ID)]

    gallery = _request(
        "GET",
        f"/api/v1/devices/{DEVICE_ID}/active-session-cache"
        f"?session_id={SESSION_ID}&model_name={MODEL_NAME}&model_version={MODEL_VERSION}",
    )
    assert gallery.status_code == 200, gallery.text
    assert gallery.json()["roster"][0]["student_id"] == str(STUDENT_ID)


def test_credential_renewal_with_previous_token_is_coded_unauthorized(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    first = _request("POST", f"/api/v1/devices/{DEVICE_ID}/credentials/renew")
    assert first.status_code == 200, first.text
    retry_with_previous = _request(
        "POST", f"/api/v1/devices/{DEVICE_ID}/credentials/renew", token=TOKEN
    )
    assert retry_with_previous.status_code == 401
    assert (
        retry_with_previous.json()["error"]["code"]
        == "device_credential_rotation_requires_current"
    )


def test_backlogged_event_does_not_refresh_device_heartbeat(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from presensi_api.device_health import device_health_filter, device_health_status

    monkeypatch.setenv("PRESENSI_DEVICE_HEARTBEAT_TIMEOUT_SECONDS", "60")
    factory, _time_data = runtime_database
    stale = datetime.now(UTC) - timedelta(minutes=5)
    with factory.begin() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        device.last_seen_at = stale
        device.camera_status = "online"

    def assert_health(expected: Literal["online", "offline"]) -> None:
        with factory() as session:
            device = session.get(Device, DEVICE_ID)
            assert device is not None
            now = datetime.now(UTC)
            assert device_health_status(device, now=now) == expected
            result = session.scalar(
                select(Device.id).where(
                    Device.id == DEVICE_ID, device_health_filter(expected, now=now)
                )
            )
            assert result == DEVICE_ID

    assert_health("offline")
    event = _request(
        "POST",
        f"/api/v1/devices/{DEVICE_ID}/recognition-events",
        json_body={
            "event_id": str(uuid4()),
            "device_id": str(DEVICE_ID),
            "session_id": str(SESSION_ID),
            "outcome": "no_match",
            "student_id": None,
            "occurred_at": stale.isoformat(),
            "model_name": MODEL_NAME,
            "model_version": MODEL_VERSION,
        },
    )
    assert event.status_code == 200, event.text
    assert event.json()["decision"] == "no_attendance"
    assert_health("offline")

    heartbeat = _request(
        "POST",
        f"/api/v1/devices/{DEVICE_ID}/device-heartbeat",
        json_body={"camera_status": "online"},
    )
    assert heartbeat.status_code == 200, heartbeat.text
    assert_health("online")


def test_device_heartbeat_persists_edge_queue_backlog(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    factory, _time_data = runtime_database
    response = _request(
        "POST",
        f"/api/v1/devices/{DEVICE_ID}/device-heartbeat",
        json_body={
            "camera_status": "online",
            "queue_status": {"pending_events": 7, "dead_letter_events": 2},
        },
    )

    assert response.status_code == 200, response.text
    with factory() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        assert device.pending_events == 7
        assert device.dead_letter_events == 2
        assert device.queue_updated_at is not None
        assert device.camera_status == "online"


def test_device_queue_capacity_state_matches_health_filter_and_freshness(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from presensi_api.device_health import device_health_filter, queue_saturation_state

    factory, _ = runtime_database
    monkeypatch.setenv("PRESENSI_DEVICE_HEARTBEAT_TIMEOUT_SECONDS", "60")
    monkeypatch.setenv("PRESENSI_DEVICE_QUEUE_WARNING_DEPTH", "50")
    path = f"/api/v1/devices/{DEVICE_ID}/device-heartbeat"
    counts: dict[str, object] = {"pending_events": 2, "dead_letter_events": 0}

    def heartbeat(queue: dict[str, object] | None = None) -> httpx.Response:
        body: dict[str, object] = {"camera_status": "online"}
        if queue is not None:
            body["queue_status"] = queue
        return _request("POST", path, json_body=body)

    def assert_state(
        expected: Literal["full", "available", "unknown", "stale"],
        health: Literal["online", "warning"],
    ) -> None:
        with factory() as session:
            device = session.get(Device, DEVICE_ID)
            assert device is not None
            now = datetime.now(UTC)
            assert device_health_status(device, now=now) == health
            assert queue_saturation_state(device, now=now) == expected
            assert (
                session.scalar(
                    select(Device.id).where(
                        Device.id == DEVICE_ID, device_health_filter(health, now=now)
                    )
                )
                == DEVICE_ID
            )
            opposite: Literal["online", "warning"] = (
                "warning" if health == "online" else "online"
            )
            assert (
                session.scalar(
                    select(Device.id).where(
                        Device.id == DEVICE_ID, device_health_filter(opposite, now=now)
                    )
                )
                is None
            )

    response = heartbeat(counts)
    assert response.status_code == 200, response.text
    assert response.json()["queue_saturation_supported"] is True
    assert_state("unknown", "online")

    for wrong in (1, "true", "false"):
        assert heartbeat({**counts, "is_saturated": wrong}).status_code == 422
    response = heartbeat({**counts, "is_saturated": True})
    assert response.status_code == 200, response.text
    assert_state("full", "warning")
    with factory.begin() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        device.queue_updated_at = datetime.now(UTC) - timedelta(seconds=61)
    assert heartbeat().status_code == 200
    assert_state("stale", "online")

    response = heartbeat({**counts, "pending_events": 1, "is_saturated": False})
    assert response.status_code == 200, response.text
    assert_state("available", "online")
    assert heartbeat(counts).status_code == 200
    assert_state("unknown", "online")


def test_device_heartbeat_updates_and_clears_latency_summary(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    factory, _time_data = runtime_database
    response = _request(
        "POST",
        f"/api/v1/devices/{DEVICE_ID}/device-heartbeat",
        json_body={"latency_summary": {"p50_ms": 18.2, "p95_ms": 42.7}},
    )
    assert response.status_code == 200, response.text
    with factory() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        assert device.latency_summary == {"p50_ms": 18.2, "p95_ms": 42.7}

    response = _request(
        "POST",
        f"/api/v1/devices/{DEVICE_ID}/device-heartbeat",
        json_body={"latency_summary": None},
    )
    assert response.status_code == 200, response.text
    with factory() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        assert device.latency_summary is None


def test_device_health_warns_on_dead_letter_backlog(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    factory, _time_data = runtime_database
    with factory.begin() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        device.last_seen_at = datetime.now(UTC)
        device.camera_enabled = True
        device.camera_status = "online"
        device.pending_events = 3
        device.dead_letter_events = 1

    with factory() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        assert device_health_status(device) == "warning"


def test_device_health_warns_on_deep_pending_backlog(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRESENSI_DEVICE_QUEUE_WARNING_DEPTH", "5")
    factory, _time_data = runtime_database
    with factory.begin() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        device.last_seen_at = datetime.now(UTC)
        device.camera_enabled = True
        device.camera_status = "online"
        device.pending_events = 9
        device.dead_letter_events = 0

    with factory() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        assert device_health_status(device) == "warning"


def test_device_health_stays_online_without_queue_reports(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    factory, _time_data = runtime_database
    with factory.begin() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        device.last_seen_at = datetime.now(UTC)
        device.camera_enabled = True
        device.camera_status = "online"

    with factory() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        assert device.pending_events is None
        assert device_health_status(device) == "online"


@pytest.mark.parametrize("runtime_database", ["sqlite", "postgresql"], indirect=True)
def test_adjacent_preview_windows_do_not_duplicate_stored_templates(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    factory, _ = runtime_database
    timezone_name, now = _safe_runtime_clock(datetime.now(UTC))
    local_date = now.date()
    next_start = (now + timedelta(minutes=5)).time()
    with factory.begin() as session:
        schedule = session.scalars(select(PracticumSchedule)).one()
        schedule.weekday = local_date.weekday()
        schedule.start_time = (now - timedelta(minutes=5)).time()
        schedule.end_time = next_start
        schedule.timezone_name = timezone_name
        schedule.effective_from = local_date
        attendance = session.get(AttendanceSession, SESSION_ID)
        assert attendance is not None
        attendance.status = "closed"
        attendance.closed_at = datetime.now(UTC)
        other_class = SchoolClass(
            code="X-FOLLOWING",
            name="Following Class",
            grade=10,
            academic_year="2027-2028",
        )
        session.add(other_class)
        session.flush()
        session.add_all(
            [
                ClassStudent(class_id=other_class.id, student_id=STUDENT_ID),
                PracticumSchedule(
                    class_id=other_class.id,
                    laboratory_id=schedule.laboratory_id,
                    teacher_user_id=schedule.teacher_user_id,
                    subject="Following Practicum",
                    weekday=local_date.weekday(),
                    start_time=next_start,
                    end_time=(now + timedelta(minutes=30)).time(),
                    timezone_name=timezone_name,
                    effective_from=local_date,
                ),
            ]
        )

    # Both adjacent schedules are within the same lab's 15-minute preview
    # window. Preserve both classes but send each stored capture only once.
    response = _request(
        "GET",
        f"/api/v1/devices/{DEVICE_ID}/preview-gallery"
        f"?model_name={MODEL_NAME}&model_version={MODEL_VERSION}",
    )
    assert response.status_code == 200, response.text
    roster = response.json()["roster"]
    assert len(roster) == 1
    student = roster[0]
    assert student["student_id"] == str(STUDENT_ID)
    assert student["class_names"] == ["Following Class", "Runtime Class"]
    templates = student["templates"]
    assert len(templates) == 2
    assert {tuple(template["values"]) for template in templates} == {
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
    }


@pytest.mark.parametrize("runtime_database", ["sqlite", "postgresql"], indirect=True)
def test_edge_retry_after_closed_correction_returns_full_current_record(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
) -> None:
    factory, _ = runtime_database
    now = datetime.now(UTC).replace(microsecond=0)
    with factory.begin() as db:
        schedule = db.scalars(select(PracticumSchedule)).one()
        timezone_name, local_now = _safe_runtime_clock(now)
        schedule.timezone_name = timezone_name
        schedule.weekday = local_now.weekday()
        schedule.effective_from = local_now.date() - timedelta(days=1)
        teacher_id = schedule.teacher_user_id
        running = db.get(AttendanceSession, SESSION_ID)
        assert running is not None
        running.opened_at = now - timedelta(minutes=2)

    captured = now - timedelta(minutes=1)
    corrected_arrival = captured + timedelta(seconds=10)
    event = {
        "event_id": str(uuid4()),
        "device_id": str(DEVICE_ID),
        "session_id": str(SESSION_ID),
        "student_id": str(STUDENT_ID),
        "outcome": "matched",
        "similarity": 0.93,
        "occurred_at": captured.astimezone(ZoneInfo("Asia/Jakarta")).isoformat(),
        "model_name": MODEL_NAME,
        "model_version": MODEL_VERSION,
    }
    edge_endpoint = f"/api/v1/devices/{DEVICE_ID}/recognition-events"
    first = _request("POST", edge_endpoint, json_body=event)
    assert first.status_code == 200, first.text
    initial = first.json()
    assert initial["decision"] == "attendance_recorded"
    assert initial["replayed"] is False

    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=teacher_id,
        full_name="Synthetic Teacher",
        email="teacher@example.test",
        roles=frozenset({RoleCode.TEACHER}),
        extra_permissions=frozenset({Permission.ATTENDANCE_CORRECT_CLOSED}),
    )

    async def close_and_correct() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            closed = await client.post(f"/api/v1/sessions/{SESSION_ID}/close")
            assert closed.status_code == 200, closed.text
            return await client.post(
                f"/api/v1/attendance/sessions/{SESSION_ID}/manual-marks",
                json={
                    "student_id": str(STUDENT_ID),
                    "status": "present",
                    "occurred_at": corrected_arrival.isoformat(),
                    "note": "Diubah berdasarkan catatan guru ketika kamera bermasalah.",
                },
            )

    manual = asyncio.run(close_and_correct())
    assert manual.status_code == 201, manual.text
    current_record = manual.json()["record"]
    assert current_record["id"] == initial["attendance"]["id"]
    assert current_record["source"] == "manual"
    assert current_record["recognition_event_id"] is None
    assert current_record["rule_version"] == 15
    assert datetime.fromisoformat(current_record["occurred_at"]) == corrected_arrival

    retry = _request("POST", edge_endpoint, json_body=event)
    assert retry.status_code == 200, retry.text
    replay = retry.json()
    assert replay["decision"] == "attendance_recorded"
    assert replay["replayed"] is True
    assert replay["recognition_event_id"] == initial["recognition_event_id"]
    # Backends may encode the same timestamp at the DB connection's offset.
    replayed_record = replay["attendance"]
    assert replayed_record == {
        **current_record,
        "occurred_at": corrected_arrival.isoformat().replace("+00:00", "Z"),
    }
    assert datetime.fromisoformat(initial["attendance"]["occurred_at"]) == captured
    assert initial["attendance"]["rule_version"] == 15
    with factory() as db:
        saved_event = db.scalars(select(RecognitionEvent)).one()
        assert as_utc(saved_event.occurred_at) == captured
        assert db.scalars(select(AttendanceRecord)).one().source == "manual"


def test_identity_preview_gallery_requires_both_credentials_and_is_session_independent(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from presensi_api.api.security.dependencies import (
        get_auth_settings,
        issue_access_token,
    )
    from presensi_api.db.models import Role, UserRole

    monkeypatch.setenv("JWT_SECRET", "synthetic-identity-preview-test-key-1234567890")
    factory, _ = runtime_database
    with factory.begin() as session:
        admin = User(
            email="preview-admin@example.test",
            full_name="Test Admin",
            password_hash="synthetic",
        )
        outsider = User(
            email="preview-teacher@example.test",
            full_name="Test Teacher",
            password_hash="synthetic",
        )
        admin_role = Role(code="ADMIN", name="Admin")
        teacher_role = Role(code="TEACHER", name="Teacher")
        session.add_all([admin, outsider, admin_role, teacher_role])
        session.flush()
        session.add_all(
            [
                UserRole(user_id=admin.id, role_id=admin_role.id),
                UserRole(user_id=outsider.id, role_id=teacher_role.id),
            ]
        )
        admin_id, outsider_id = admin.id, outsider.id
        cls = SchoolClass(
            code="XI-OTHER",
            name="Other Active Class",
            grade=11,
            academic_year="2026-2027",
        )
        other = Student(student_number="OTHER-001", full_name="Synthetic Other Student")
        session.add_all([cls, other])
        session.flush()
        session.add(ClassStudent(class_id=cls.id, student_id=other.id))
        other_id, template_id = other.id, uuid4()
        encrypted = FaceTemplateKeyring.from_environment().encrypt(
            (0.0, 0.0, 1.0),
            template_id=template_id,
            student_id=other_id,
            model_name=MODEL_NAME,
            model_version=MODEL_VERSION,
        )
        session.add(
            FaceTemplate(
                id=template_id,
                student_id=other_id,
                model_name=MODEL_NAME,
                model_version=MODEL_VERSION,
                embedding_ciphertext=encrypted.ciphertext,
                encryption_key_id=encrypted.key_id,
                embedding_dimension=encrypted.dimension,
                quality_metadata={"score": 0.95},
            )
        )
    admin_token, _ = issue_access_token(admin_id, get_auth_settings())
    outsider_token, _ = issue_access_token(outsider_id, get_auth_settings())
    url = (
        f"/api/v1/devices/{DEVICE_ID}/identity-preview-gallery"
        f"?model_name={MODEL_NAME}&model_version={MODEL_VERSION}"
    )
    assert _request("GET", url).status_code == 401
    assert _request("GET", url, operator_token=outsider_token).status_code == 403
    assert (
        _request("GET", url, token="wrong", operator_token=admin_token).status_code
        == 401
    )
    access = _request("GET", url + "&access_only=true", operator_token=admin_token)
    assert access.status_code == 200, access.text
    assert access.json()["roster"] == []
    for state in ("active", "closed"):
        if state == "closed":
            with factory.begin() as session:
                active = session.get(AttendanceSession, SESSION_ID)
                assert active is not None
                active.status = "closed"
        response = _request("GET", url, operator_token=admin_token)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        roster = response.json()["roster"]
        assert {row["student_id"] for row in roster} == {str(STUDENT_ID), str(other_id)}
        assert next(row for row in roster if row["student_id"] == str(other_id))[
            "class_names"
        ] == ["Other Active Class"]
    with factory.begin() as session:
        template = session.get(FaceTemplate, template_id)
        assert template is not None
        template.revoked_at = datetime.now(UTC)
        assert session.query(AttendanceRecord).count() == 0
    response = _request("GET", url, operator_token=admin_token)
    assert response.status_code == 200
    assert {row["student_id"] for row in response.json()["roster"]} == {str(STUDENT_ID)}
    # An authenticated STB must never receive the Edge-only gallery, even
    # with an admin operator token. A future relay must use its own contract.
    with factory.begin() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None
        device.device_type = "camera_gateway"
        device.deployment_profile = "STB_GATEWAY"
    denied = _request("GET", url, operator_token=admin_token)
    assert denied.status_code == 409
    assert denied.json()["error"]["code"] == "identity_preview_unavailable"
    assert "roster" not in denied.json()
    with factory() as session:
        assert session.query(AttendanceRecord).count() == 0
