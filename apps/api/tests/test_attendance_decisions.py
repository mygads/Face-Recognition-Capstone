from __future__ import annotations

import asyncio
from collections.abc import Callable, Generator
from datetime import UTC, datetime, time, timedelta, tzinfo
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AttendanceRecord,
    AttendanceSession,
    ClassStudent,
    Device,
    Laboratory,
    PracticumSchedule,
    RecognitionEvent,
    SchoolClass,
    SessionStudent,
    Student,
    User,
)
from presensi_api.db.session import get_db_session
from presensi_api.main import app
from presensi_api.session_lifecycle import as_utc


class _FrozenDecisionClock(datetime):
    """Deterministic clock for the decision fixture (R27).

    ``close_expired_sessions`` derives the deadline from ``opened_at``'s local
    date, so opening "30 minutes ago" near midnight (WIB) lands on the previous
    day and the session is legitimately auto-closed before the event posts
    (14 failures in the 00:00-00:30 WIB window). Freezing product + fixture
    time at local noon keeps every relative assertion exact at any hour.
    """

    _frozen_base: datetime = datetime.combine(
        datetime.now(ZoneInfo("Asia/Jakarta")).date(),
        time(12, 0),
        tzinfo=ZoneInfo("Asia/Jakarta"),
    ).astimezone(UTC)

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> _FrozenDecisionClock:
        if tz is None:
            return cast("_FrozenDecisionClock", cls._frozen_base.replace(tzinfo=None))
        return cast("_FrozenDecisionClock", cls._frozen_base.astimezone(tz))


def frozen_now_utc() -> datetime:
    """Now on the fixture clock (frozen at local noon while it runs).

    Lets contract tests stamp payloads on the same clock the endpoint
    validates against, instead of wall time (which fails with
    ``event_occurred_at_in_future`` on any run after 12:05 WIB).
    """
    return datetime.now(UTC)


@pytest.fixture
def attendance_database(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[sessionmaker[Session], dict[str, UUID]], None, None]:
    import sys

    from presensi_api import attendance_decision as decision_module
    from presensi_api import session_lifecycle as lifecycle_module

    monkeypatch.setattr(decision_module, "datetime", _FrozenDecisionClock)
    monkeypatch.setattr(lifecycle_module, "datetime", _FrozenDecisionClock)
    monkeypatch.setattr(sys.modules[__name__], "datetime", _FrozenDecisionClock)
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    event.listen(
        engine,
        "connect",
        lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"),
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    principal = AuthenticatedUser(
        id=UUID(int=701),
        email="teacher@example.test",
        full_name="Synthetic Teacher",
        roles=frozenset({RoleCode.TEACHER}),
    )
    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_current_user] = lambda: principal

    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    opened_at = datetime.now(UTC) - timedelta(minutes=30)
    with factory.begin() as db:
        teacher = User(
            id=principal.id,
            email=principal.email,
            full_name=principal.full_name,
            password_hash="unused-test-hash",
        )
        other_teacher = User(
            email="other-teacher@example.test",
            full_name="Another Teacher",
            password_hash="unused-test-hash",
        )
        school_class = SchoolClass(
            code="X-A",
            name="Synthetic Class",
            grade=10,
            academic_year="2026-2027",
        )
        laboratory = Laboratory(code="LAB-A", name="Lab A")
        other_laboratory = Laboratory(code="LAB-B", name="Lab B")
        student = Student(student_number="S-001", full_name="Synthetic Student")
        outside_student = Student(
            student_number="S-002", full_name="Outside Roster Student"
        )
        db.add_all(
            [
                teacher,
                other_teacher,
                school_class,
                laboratory,
                other_laboratory,
                student,
                outside_student,
            ]
        )
        db.flush()
        db.add(ClassStudent(class_id=school_class.id, student_id=student.id))
        schedule = PracticumSchedule(
            class_id=school_class.id,
            laboratory_id=laboratory.id,
            teacher_user_id=teacher.id,
            subject="Synthetic Practicum",
            weekday=local_now.weekday(),
            start_time=time(0, 0),
            end_time=time(23, 59, 59),
            timezone_name="Asia/Jakarta",
            effective_from=local_now.date(),
            effective_through=local_now.date(),
        )
        db.add(schedule)
        db.flush()
        device = Device(
            laboratory_id=laboratory.id,
            name="Synthetic Camera",
            device_type="edge_pc",
        )
        db.add(device)
        db.flush()
        attendance_session = AttendanceSession(
            practicum_schedule_id=schedule.id,
            opened_by_user_id=teacher.id,
            status="active",
            opened_at=opened_at,
            grace_period_minutes=15,
        )
        db.add(attendance_session)
        db.flush()
        db.add(
            SessionStudent(
                session_id=attendance_session.id,
                student_id=student.id,
                student_number_snapshot=student.student_number,
                full_name_snapshot=student.full_name,
            )
        )
        ids = {
            "teacher": teacher.id,
            "other_teacher": other_teacher.id,
            "class": school_class.id,
            "laboratory": laboratory.id,
            "other_laboratory": other_laboratory.id,
            "device": device.id,
            "schedule": schedule.id,
            "session": attendance_session.id,
            "student": student.id,
            "outside_student": outside_student.id,
        }
    yield factory, ids
    app.dependency_overrides.clear()
    engine.dispose()


def post_event(body: dict[str, object]) -> httpx.Response:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.post("/api/v1/attendance/recognition-events", json=body)

    return asyncio.run(send())


def event_body(
    ids: dict[str, UUID],
    *,
    event_id: UUID | None = None,
    student_id: UUID | None = None,
    occurred_at: datetime | None = None,
    outcome: str = "matched",
    liveness_passed: bool | None = True,
) -> dict[str, object]:
    now = datetime.now(UTC)
    body: dict[str, object] = {
        "event_id": str(event_id or uuid4()),
        "device_id": str(ids["device"]),
        "session_id": str(ids["session"]),
        "student_id": str(student_id or ids["student"])
        if outcome == "matched" or student_id is not None
        else None,
        "outcome": outcome,
        "similarity": "0.812345",
        "confidence": "0.987654",
        "margin": "0.123456",
        "liveness_passed": liveness_passed,
        "liveness_score": "0.998765" if liveness_passed is not None else None,
        "occurred_at": (occurred_at or now).isoformat(),
        "model_name": "synthetic-sface",
        "model_version": "test-1",
    }
    if outcome != "matched" and student_id is None:
        body["similarity"] = None
        body["confidence"] = None
        body["margin"] = None
    return body


def test_matched_event_on_manual_override_session_records_attendance(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, ids["session"])
        assert attendance_session is not None
        attendance_session.status = "manual_override"
        occurred_at = as_utc(attendance_session.opened_at) + timedelta(minutes=14)

    response = post_event(event_body(ids, occurred_at=occurred_at))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "attendance_recorded"
    assert body["reason"] is None
    assert body["attendance"]["status"] == "present"
    with factory() as db:
        record = db.scalar(select(AttendanceRecord))
        assert record is not None
        assert record.source == "face_recognition"


def test_event_on_closed_session_is_audited_without_attendance(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, ids["session"])
        assert attendance_session is not None
        attendance_session.status = "closed"
        occurred_at = as_utc(attendance_session.opened_at) + timedelta(minutes=5)

    response = post_event(event_body(ids, occurred_at=occurred_at))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "no_attendance"
    assert body["reason"] == "session_inactive"
    assert body["attendance"] is None
    with factory() as db:
        # recognition_events are always audited even when no record is created.
        assert db.scalar(select(RecognitionEvent)) is not None
        assert db.scalar(select(AttendanceRecord)) is None


@pytest.mark.parametrize("status", ["active", "manual_override"])
@pytest.mark.parametrize(
    "offset_us", [-1, 0], ids=["just-before-open", "exactly-at-open"]
)
def test_capture_must_not_predate_actual_session_opening(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
    status: str,
    offset_us: int,
) -> None:
    factory, ids = attendance_database
    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, ids["session"])
        assert attendance_session is not None
        attendance_session.status = status
        captured_at = (
            as_utc(attendance_session.opened_at) + timedelta(microseconds=offset_us)
        ).astimezone(ZoneInfo("Asia/Jakarta"))

    payload = event_body(ids, occurred_at=captured_at)
    response = post_event(payload)
    assert response.status_code == 200, response.text
    decision = response.json()
    replay = post_event(payload)
    assert replay.status_code == 200, replay.text
    assert replay.json() == {**decision, "replayed": True}

    with factory() as db:
        assert len(db.scalars(select(RecognitionEvent)).all()) == 1
        record = db.scalar(select(AttendanceRecord))
        if offset_us < 0:
            assert decision["reason"] == "session_inactive"
            assert decision["decision"] == "no_attendance"
            assert record is None
        else:
            assert decision["decision"] == "attendance_recorded"
            assert record is not None
            assert record.status == "present"


def test_present_event_persists_evidence_and_final_attendance(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    with factory() as db:
        attendance_session = db.get(AttendanceSession, ids["session"])
        assert attendance_session is not None
        occurred_at = as_utc(attendance_session.opened_at) + timedelta(minutes=14)

    response = post_event(event_body(ids, occurred_at=occurred_at))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "attendance_recorded"
    assert body["reason"] is None
    assert body["attendance"]["status"] == "present"
    assert body["attendance"]["student_id"] == str(ids["student"])
    with factory() as db:
        recognition = db.scalar(select(RecognitionEvent))
        record = db.scalar(select(AttendanceRecord))
        assert recognition is not None and record is not None
        assert recognition.event_uuid == UUID(body["event_id"])
        assert recognition.similarity == Decimal("0.812345")
        assert recognition.confidence == Decimal("0.987654")
        assert recognition.quality_metadata["liveness_passed"] is True
        attendance_decision = recognition.quality_metadata["attendance_decision"]
        assert isinstance(attendance_decision, dict)
        assert attendance_decision["status"] == "present"
        assert record.recognition_event_id == recognition.id
        assert record.source == "face_recognition"


@pytest.mark.parametrize(
    ("automatic", "minutes_after_start", "expected_status"),
    [
        (False, -1, "present"),
        (False, 0, "present"),
        (False, 1, "late"),
        (True, -1, "present"),
        (True, 15, "present"),
        (True, 16, "late"),
    ],
)
def test_early_open_grace_anchor_depends_on_session_origin(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
    automatic: bool,
    minutes_after_start: int,
    expected_status: str,
) -> None:
    factory, ids = attendance_database
    scheduled = frozen_now_utc() - timedelta(hours=1)
    local_scheduled = scheduled.astimezone(ZoneInfo("Asia/Jakarta"))
    with factory.begin() as db:
        schedule = db.get(PracticumSchedule, ids["schedule"])
        attendance_session = db.get(AttendanceSession, ids["session"])
        assert schedule is not None and attendance_session is not None
        schedule.start_time = local_scheduled.time()
        attendance_session.opened_at = scheduled - timedelta(minutes=15)
        attendance_session.opened_by_user_id = None if automatic else ids["teacher"]

    occurrence = scheduled + timedelta(minutes=minutes_after_start)
    response = post_event(event_body(ids, occurred_at=occurrence))

    assert response.status_code == 200
    assert response.json()["attendance"]["status"] == expected_status


def test_event_after_grace_period_is_late(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    with factory() as db:
        attendance_session = db.get(AttendanceSession, ids["session"])
        assert attendance_session is not None
        occurred_at = as_utc(attendance_session.opened_at) + timedelta(minutes=16)

    response = post_event(event_body(ids, occurred_at=occurred_at))

    assert response.status_code == 200
    assert response.json()["attendance"]["status"] == "late"
    with factory() as db:
        record = db.scalar(select(AttendanceRecord))
        assert record is not None and record.status == "late"


@pytest.mark.parametrize(
    ("rejection", "mutate"),
    [
        (
            "device_laboratory_mismatch",
            lambda db, ids: setattr(
                db.get(Device, ids["device"]), "laboratory_id", ids["other_laboratory"]
            ),
        ),
        (
            "session_inactive",
            lambda db, ids: setattr(
                db.get(AttendanceSession, ids["session"]), "status", "closed"
            ),
        ),
        (
            "device_inactive",
            lambda db, ids: setattr(db.get(Device, ids["device"]), "is_active", False),
        ),
    ],
)
def test_invalid_device_or_inactive_session_is_stored_without_attendance(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
    rejection: str,
    mutate: Callable[[Session, dict[str, UUID]], None],
) -> None:
    factory, ids = attendance_database
    with factory.begin() as db:
        mutate(db, ids)

    response = post_event(event_body(ids))

    assert response.status_code == 200
    assert response.json()["decision"] == "no_attendance"
    assert response.json()["reason"] == rejection
    with factory() as db:
        assert db.scalar(select(RecognitionEvent)) is not None
        assert db.scalar(select(AttendanceRecord)) is None


def test_student_must_be_in_session_roster(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database

    response = post_event(event_body(ids, student_id=ids["outside_student"]))

    assert response.status_code == 200
    assert response.json()["reason"] == "student_not_in_session_roster"
    with factory() as db:
        assert db.scalar(select(RecognitionEvent)) is not None
        assert db.scalar(select(AttendanceRecord)) is None


def test_unknown_candidate_is_preserved_as_auditable_rejection(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    unknown_student = uuid4()

    response = post_event(event_body(ids, student_id=unknown_student))

    assert response.status_code == 200
    assert response.json()["reason"] == "student_not_found"
    with factory() as db:
        recognition = db.scalar(select(RecognitionEvent))
        assert recognition is not None
        assert recognition.recognized_student_id is None
        assert recognition.outcome == "error"
        assert recognition.quality_metadata["reported_student_id"] == str(
            unknown_student
        )
        assert db.scalar(select(AttendanceRecord)) is None


@pytest.mark.parametrize(
    ("outcome", "liveness_passed", "reason"),
    [
        ("ambiguous", True, "recognition_not_matched"),
        ("no_match", None, "recognition_not_matched"),
        ("matched", False, "liveness_failed"),
    ],
)
def test_nonmatch_or_failed_liveness_cannot_finalize_attendance(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
    outcome: str,
    liveness_passed: bool | None,
    reason: str,
) -> None:
    factory, ids = attendance_database

    response = post_event(
        event_body(ids, outcome=outcome, liveness_passed=liveness_passed)
    )

    assert response.status_code == 200
    assert response.json()["reason"] == reason
    with factory() as db:
        assert db.scalar(select(RecognitionEvent)) is not None
        assert db.scalar(select(AttendanceRecord)) is None


def test_duplicate_student_session_attendance_keeps_second_event_only(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    first = post_event(event_body(ids))
    second = post_event(event_body(ids))

    assert first.status_code == second.status_code == 200
    assert first.json()["decision"] == "attendance_recorded"
    assert second.json()["reason"] == "attendance_already_recorded"
    with factory() as db:
        assert len(db.scalars(select(RecognitionEvent)).all()) == 2
        assert len(db.scalars(select(AttendanceRecord)).all()) == 1


def test_manual_mark_survives_edge_delivery_and_replay(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    note = "Synthetic outage fallback"

    async def mark_manually() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.post(
                f"/api/v1/attendance/sessions/{ids['session']}/manual-marks",
                json={
                    "student_id": str(ids["student"]),
                    "status": "present",
                    "note": note,
                    "occurred_at": (
                        frozen_now_utc() - timedelta(minutes=10)
                    ).isoformat(),
                },
            )

    manual = asyncio.run(mark_manually())
    assert manual.status_code == 201, manual.text

    payload = event_body(ids)
    first_delivery = post_event(payload)
    replay = post_event(payload)
    assert first_delivery.status_code == replay.status_code == 200
    assert first_delivery.json()["reason"] == "attendance_already_recorded"
    assert replay.json()["reason"] == "attendance_already_recorded"
    assert first_delivery.json()["event_id"] == replay.json()["event_id"]

    with factory() as db:
        record = db.scalars(select(AttendanceRecord)).one()
        recognition = db.scalars(select(RecognitionEvent)).one()
        assert str(record.id) == manual.json()["record"]["id"]
        assert record.source == "manual"
        assert record.status == "present"
        assert record.recorded_by_user_id == ids["teacher"]
        assert record.recognition_event_id is None
        assert record.note == note
        assert str(recognition.event_uuid) == first_delivery.json()["event_id"]


def test_concurrent_duplicate_keeps_audit_event_and_reports_clean_duplicate(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A UNIQUE violation racing the pre-check must not abort the audit event."""
    factory, ids = attendance_database
    real_flush = Session.flush

    def fail_record_flush(self: Session) -> None:
        if any(isinstance(obj, AttendanceRecord) for obj in self.new):
            raise IntegrityError(
                "INSERT INTO attendance_records",
                {},
                Exception("uq_attendance_records_session_student"),
            )
        real_flush(self)

    monkeypatch.setattr(Session, "flush", fail_record_flush)

    response = post_event(event_body(ids))

    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "no_attendance"
    assert response.json()["reason"] == "attendance_already_recorded"
    with factory() as db:
        assert db.scalar(select(RecognitionEvent)) is not None
        assert db.scalar(select(AttendanceRecord)) is None


def test_concurrent_duplicate_event_id_replays_winner_instead_of_500(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A UNIQUE(event_uuid) violation racing the pre-check must replay cleanly.

    The concurrent winner is pre-committed; the pre-check is forced to miss it
    once (simulating the interleaving) and the event flush is forced to raise
    (simulating the loser's UNIQUE violation). The loser must answer with the
    winner's decision instead of a 500.
    """
    from presensi_api import attendance_decision as decision_module
    from presensi_api.api.v1.schemas.attendance import RecognitionEventRequest

    factory, ids = attendance_database
    occurred_at = datetime.now(UTC).replace(microsecond=0)
    body = event_body(ids, event_id=uuid4(), occurred_at=occurred_at)
    fingerprint = decision_module._request_fingerprint(
        RecognitionEventRequest.model_validate(body)
    )
    with factory.begin() as db:
        winner = RecognitionEvent(
            event_uuid=UUID(str(body["event_id"])),
            session_id=ids["session"],
            device_id=ids["device"],
            recognized_student_id=ids["student"],
            occurred_at=occurred_at,
            outcome="matched",
            model_name="synthetic-sface",
            model_version="test-1",
            confidence=Decimal("0.987654"),
            similarity=Decimal("0.812345"),
            margin=Decimal("0.123456"),
            quality_metadata={"idempotency_fingerprint": fingerprint},
        )
        db.add(winner)
        db.flush()
        db.add(
            AttendanceRecord(
                session_id=ids["session"],
                student_id=ids["student"],
                recognition_event_id=winner.id,
                recorded_by_user_id=None,
                status="present",
                source="face_recognition",
            )
        )

    real_scalar = Session.scalar
    missed = {"count": 0}

    def miss_precheck_once(
        self: Session, statement: Any, *args: Any, **kwargs: Any
    ) -> Any:
        if (
            missed["count"] == 0
            and "FROM recognition_events" in str(statement)
            and "event_uuid" in str(statement)
        ):
            missed["count"] = 1
            return None
        return real_scalar(self, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "scalar", miss_precheck_once)
    real_flush = Session.flush

    def fail_event_flush(self: Session) -> None:
        if any(isinstance(obj, RecognitionEvent) for obj in self.new):
            raise IntegrityError(
                "INSERT INTO recognition_events",
                {},
                Exception("uq_recognition_events_event_uuid"),
            )
        real_flush(self)

    monkeypatch.setattr(Session, "flush", fail_event_flush)

    response = post_event(body)

    assert missed["count"] == 1
    assert response.status_code == 200, response.text
    assert response.json()["replayed"] is True
    assert response.json()["decision"] == "attendance_recorded"
    assert response.json()["attendance"]["status"] == "present"
    with factory() as db:
        assert len(db.scalars(select(RecognitionEvent)).all()) == 1
        assert len(db.scalars(select(AttendanceRecord)).all()) == 1


def test_same_event_id_retry_is_idempotent_and_returns_original_decision(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    body = event_body(ids, event_id=uuid4())

    first = post_event(body)
    retry = post_event(body)

    assert first.status_code == retry.status_code == 200
    assert first.json()["attendance"] == retry.json()["attendance"]
    assert first.json()["replayed"] is False
    assert retry.json()["replayed"] is True
    with factory() as db:
        assert len(db.scalars(select(RecognitionEvent)).all()) == 1
        assert len(db.scalars(select(AttendanceRecord)).all()) == 1


def test_reusing_event_id_with_different_payload_conflicts(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    event_id = uuid4()
    original = event_body(ids, event_id=event_id)
    changed = event_body(ids, event_id=event_id)
    changed["similarity"] = "0.812346"

    first = post_event(original)
    conflict = post_event(changed)

    assert first.status_code == 200
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "event_id_reused"
    with factory() as db:
        assert len(db.scalars(select(RecognitionEvent)).all()) == 1
        assert len(db.scalars(select(AttendanceRecord)).all()) == 1


def test_teacher_cannot_submit_another_teachers_session(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = attendance_database
    with factory.begin() as db:
        schedule = db.get(PracticumSchedule, ids["schedule"])
        assert schedule is not None
        schedule.teacher_user_id = ids["other_teacher"]

    response = post_event(event_body(ids))

    assert response.status_code == 200
    assert response.json()["reason"] == "session_not_accessible"
    with factory() as db:
        assert db.scalar(select(RecognitionEvent)) is not None
        assert db.scalar(select(AttendanceRecord)) is None


def test_event_stamped_in_the_future_is_rejected_without_persisting(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRESENSI_EVENT_FUTURE_SKEW_SECONDS", "300")
    factory, ids = attendance_database
    future = datetime.now(UTC) + timedelta(hours=2)

    response = post_event(event_body(ids, occurred_at=future))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "event_occurred_at_in_future"
    with factory() as db:
        assert db.scalar(select(RecognitionEvent)) is None
        assert db.scalar(select(AttendanceRecord)) is None


def test_event_within_clock_skew_allowance_is_accepted(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PRESENSI_EVENT_FUTURE_SKEW_SECONDS", "300")
    factory, ids = attendance_database
    near_future = datetime.now(UTC) + timedelta(minutes=2)

    response = post_event(event_body(ids, occurred_at=near_future))

    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "attendance_recorded"
    with factory() as db:
        assert db.scalar(select(RecognitionEvent)) is not None


def test_retry_after_manual_edit_returns_current_record_not_no_attendance(
    attendance_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    """Regresi P0: edit manual melepas tautan event, tetapi retry jaringan
    dengan event_uuid sama harus tetap idempoten (kembalikan catatan final,
    bukan no_attendance)."""
    factory, ids = attendance_database
    body = event_body(ids, event_id=uuid4())

    async def post_mark(payload: dict[str, object]) -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.post(
                f"/api/v1/attendance/sessions/{ids['session']}/manual-marks",
                json=payload,
            )

    first = post_event(body)
    assert first.status_code == 200, first.text
    assert first.json()["decision"] == "attendance_recorded"

    edited = asyncio.run(
        post_mark(
            {
                "student_id": str(ids["student"]),
                "status": "late",
                "note": "Koreksi manual pasca-scan.",
            },
        )
    )
    assert edited.status_code == 201, edited.text
    assert edited.json()["record"]["source"] == "manual"
    assert edited.json()["record"]["recognition_event_id"] is None

    retry = post_event(body)
    assert retry.status_code == 200, retry.text
    assert retry.json()["replayed"] is True
    assert retry.json()["decision"] == "attendance_recorded"
    assert retry.json()["attendance"]["status"] == "late"
    assert retry.json()["attendance"]["source"] == "manual"
    with factory() as db:
        assert len(db.scalars(select(RecognitionEvent)).all()) == 1
        assert len(db.scalars(select(AttendanceRecord)).all()) == 1
