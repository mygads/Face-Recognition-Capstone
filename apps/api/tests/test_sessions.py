from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta, tzinfo
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.roles import AuthenticatedUser, Permission, RoleCode
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AttendanceSession,
    AuditLog,
    ClassStudent,
    LaborantLabAssignment,
    Laboratory,
    PracticumSchedule,
    SchoolClass,
    SessionStudent,
    Student,
    User,
)
from presensi_api.db.session import get_db_session
from presensi_api.main import app
from presensi_api.session_lifecycle import (
    auto_open_due_sessions,
    close_expired_sessions,
    scheduled_end_at,
)

ADMIN_ID = UUID(int=44)


@pytest.fixture
def api_database() -> Generator[sessionmaker[Session], None, None]:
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

    app.dependency_overrides[get_db_session] = override_db
    principal = AuthenticatedUser(
        id=UUID(int=43),
        email="teacher@example.test",
        full_name="Test Teacher",
        roles=frozenset({RoleCode.TEACHER}),
    )
    app.dependency_overrides[get_current_user] = lambda: principal
    timezone = ZoneInfo("Asia/Jakarta")
    now_local = datetime.now(timezone)
    current_date = now_local.date()
    with factory.begin() as session:
        teacher = User(
            id=principal.id,
            email=principal.email,
            full_name=principal.full_name,
            password_hash="unused-test-hash",
        )
        admin = User(
            id=ADMIN_ID,
            email="admin@example.test",
            full_name="Test Admin",
            password_hash="unused-test-hash",
        )
        school_class = SchoolClass(
            code="X-A",
            name="Kelas X A",
            grade=10,
            academic_year="2026-2027",
        )
        first = Student(student_number="S-001", full_name="Siswa Satu")
        second = Student(student_number="S-002", full_name="Siswa Dua")
        session.add_all([teacher, admin, school_class, first, second])
        session.flush()
        schedule = PracticumSchedule(
            class_id=school_class.id,
            laboratory_id=make_laboratory(session).id,
            teacher_user_id=teacher.id,
            subject="Praktikum Sintetis",
            weekday=now_local.weekday(),
            start_time=time(0, 0),
            end_time=time(23, 59),
            timezone_name="Asia/Jakarta",
            effective_from=current_date,
            effective_through=current_date,
        )
        session.add(schedule)
        session.flush()
        session.add_all(
            [
                ClassStudent(class_id=school_class.id, student_id=first.id),
                ClassStudent(class_id=school_class.id, student_id=second.id),
            ]
        )
    yield factory
    app.dependency_overrides.clear()
    engine.dispose()


def make_laboratory(session: Session) -> Laboratory:
    laboratory = Laboratory(code="LAB-1", name="Lab Biologi")
    session.add(laboratory)
    session.flush()
    return laboratory


def request(
    method: str,
    path: str,
    body: dict[str, object] | None = None,
    params: dict[str, str] | None = None,
) -> httpx.Response:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.request(method, path, json=body, params=params)

    return asyncio.run(send())


def schedule_id(factory: sessionmaker[Session]) -> UUID:
    with factory() as session:
        schedule = session.scalars(select(PracticumSchedule)).first()
        assert schedule is not None
        return schedule.id


def test_open_session_snapshots_roster_and_closes_manually(
    api_database: sessionmaker[Session],
) -> None:
    practicum_schedule_id = schedule_id(api_database)
    # Open inside the automatic window so this path asserts the active status.
    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    with api_database.begin() as session:
        schedule = session.scalars(select(PracticumSchedule)).one()
        schedule.start_time = max(midnight, local_now - timedelta(minutes=5)).time()
        schedule.end_time = time(23, 59)
    missing = request("GET", f"/api/v1/sessions/{UUID(int=800)}")
    assert missing.status_code == 404

    opened = request(
        "POST",
        "/api/v1/sessions",
        {
            "practicum_schedule_id": str(practicum_schedule_id),
            "grace_period_minutes": 7,
        },
    )
    assert opened.status_code == 201
    session_data = opened.json()
    session_id = session_data["id"]
    assert session_data["status"] == "active"
    assert session_data["grace_period_minutes"] == 7
    assert session_data["student_count"] == 2

    with api_database.begin() as session:
        snapshot = session.scalars(
            select(SessionStudent)
            .where(SessionStudent.session_id == UUID(session_id))
            .order_by(SessionStudent.student_number_snapshot)
        ).all()
        assert [
            (item.student_number_snapshot, item.full_name_snapshot) for item in snapshot
        ] == [
            ("S-001", "Siswa Satu"),
            ("S-002", "Siswa Dua"),
        ]
        added_student = Student(student_number="S-003", full_name="Siswa Tiga")
        session.add(added_student)
        session.flush()
        roster_schedule = session.get(PracticumSchedule, practicum_schedule_id)
        assert roster_schedule is not None
        session.add(
            ClassStudent(class_id=roster_schedule.class_id, student_id=added_student.id)
        )

    duplicate_open = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(practicum_schedule_id)},
    )
    assert duplicate_open.status_code == 409
    assert duplicate_open.json()["error"]["code"] == "session_already_active"

    status_response = request("GET", f"/api/v1/sessions/{session_id}")
    assert status_response.status_code == 200
    assert status_response.json()["student_count"] == 2

    closed = request("POST", f"/api/v1/sessions/{session_id}/close")
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"
    closed_again = request("POST", f"/api/v1/sessions/{session_id}/close")
    assert closed_again.status_code == 200
    assert closed_again.json()["status"] == "closed"


def test_session_grace_period_defaults_to_fifteen_minutes(
    api_database: sessionmaker[Session],
) -> None:
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert opened.status_code == 201
    assert opened.json()["grace_period_minutes"] == 15


def test_session_opening_policy_is_admin_managed_and_auto_opens_once(
    api_database: sessionmaker[Session],
) -> None:
    current = request(
        "GET",
        "/api/v1/sessions/policy",
    )
    assert current.status_code == 200
    assert current.json()["mode"] == "manual"
    assert current.json()["auto_open_minutes_before"] == 0
    assert current.json()["auto_open_minutes_after"] == 15

    policy_payload = {
        "mode": "automatic",
        "auto_open_minutes_before": 0,
        "auto_open_minutes_after": 15,
        "default_grace_period_minutes": 12,
    }
    denied = request("PUT", "/api/v1/sessions/policy", policy_payload)
    assert denied.status_code == 403

    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=ADMIN_ID,
        email="admin@example.test",
        full_name="Test Admin",
        roles=frozenset({RoleCode.ADMIN}),
    )
    published = request("PUT", "/api/v1/sessions/policy", policy_payload)
    assert published.status_code == 200, published.text
    assert published.json()["revision"] == 1

    automatic = request("GET", "/api/v1/sessions/openable-schedules")
    assert automatic.status_code == 200
    # Manual open stays available as the override path even under a global
    # automatic policy, so the teacher still sees today's schedule.
    assert [item["id"] for item in automatic.json()] == [str(schedule_id(api_database))]

    now = datetime(2026, 10, 5, 2, 5, tzinfo=UTC)  # Monday 09:05 in Jakarta.
    with api_database.begin() as session:
        teacher = session.get(User, UUID(int=43))
        assert teacher is not None
        # The worker follows the per-teacher opening mode, not the global
        # policy mode, so opt the fixture teacher into automatic opening.
        teacher.opening_mode = "automatic"
        schedule = session.scalars(select(PracticumSchedule)).one()
        schedule.weekday = 0
        schedule.start_time = time(9, 0)
        schedule.end_time = time(11, 0)
        schedule.timezone_name = "Asia/Jakarta"
        schedule.effective_from = now.astimezone(ZoneInfo("Asia/Jakarta")).date()
        schedule.effective_through = None

    with api_database() as session:
        assert (
            auto_open_due_sessions(
                session,
                policy=policy_payload,
                now=now,
            )
            == 1
        )
    with api_database() as session:
        opened = session.scalars(
            select(AttendanceSession).where(AttendanceSession.status == "active")
        ).one()
        assert opened.opened_by_user_id is None
        assert opened.grace_period_minutes == 12
        assert (
            session.scalar(
                select(func.count())
                .select_from(SessionStudent)
                .where(SessionStudent.session_id == opened.id)
            )
            == 2
        )
        auto_audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "attendance_session.opened_automatically"
            )
        )
        assert auto_audit is not None

    with api_database() as session:
        assert (
            auto_open_due_sessions(
                session,
                policy=policy_payload,
                now=now + timedelta(minutes=1),
            )
            == 0
        )


def test_closed_session_stays_closed_until_next_scheduled_occurrence(
    api_database: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    timezone = ZoneInfo("Asia/Jakarta")
    opened_at = datetime(2026, 10, 5, 6, 56, tzinfo=timezone)
    closed_at = opened_at + timedelta(minutes=2)
    next_tick = opened_at + timedelta(minutes=5)
    # The retry crosses UTC midnight, but is still the same Monday in Jakarta.
    assert closed_at.astimezone(UTC).date() != next_tick.astimezone(UTC).date()
    policy: dict[str, object] = {
        "auto_open_minutes_before": 0,
        "auto_open_minutes_after": 15,
    }
    with api_database.begin() as session:
        teacher = session.get(User, UUID(int=43))
        assert teacher is not None
        teacher.opening_mode = "automatic"
        schedule = session.scalars(select(PracticumSchedule)).one()
        schedule.weekday = opened_at.weekday()
        schedule.start_time = time(6, 55)
        schedule.end_time = time(9)
        schedule.effective_from = opened_at.date()
        schedule.effective_through = None

    with api_database() as session:
        assert (
            auto_open_due_sessions(
                session, policy=policy, now=opened_at.astimezone(UTC)
            )
            == 1
        )
        session_id = session.scalars(select(AttendanceSession)).one().id

    class CloseTime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return closed_at.astimezone(tz) if tz else closed_at.replace(tzinfo=None)

    monkeypatch.setattr("presensi_api.api.v1.routers.sessions.datetime", CloseTime)
    closed = request("POST", f"/api/v1/sessions/{session_id}/close")
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "closed"

    with api_database() as session:
        assert (
            auto_open_due_sessions(
                session, policy=policy, now=next_tick.astimezone(UTC)
            )
            == 0
        )
        rows = session.scalars(select(AttendanceSession)).all()
        assert [(row.id, row.status) for row in rows] == [(session_id, "closed")]
        assert (
            auto_open_due_sessions(
                session,
                policy=policy,
                now=(opened_at + timedelta(weeks=1)).astimezone(UTC),
            )
            == 1
        )
        running = session.scalars(
            select(AttendanceSession).where(AttendanceSession.status == "active")
        ).one()
        assert running.id != session_id


def test_session_auto_closes_at_local_schedule_end(
    api_database: sessionmaker[Session],
) -> None:
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert opened.status_code == 201
    session_id = UUID(opened.json()["id"])
    with api_database() as session:
        attendance_session = session.get(AttendanceSession, session_id)
        practicum_schedule_id = schedule_id(api_database)
        schedule = session.get(PracticumSchedule, practicum_schedule_id)
        assert attendance_session is not None and schedule is not None
        end_at = scheduled_end_at(schedule, attendance_session.opened_at)

    with api_database() as session:
        assert close_expired_sessions(session, now=end_at + timedelta(seconds=1)) == 1
        attendance_session = session.get(AttendanceSession, session_id)
        assert attendance_session is not None
        assert attendance_session.status == "closed"
        assert attendance_session.closed_at is not None
        assert attendance_session.closed_at.replace(tzinfo=UTC) == end_at

    current = request("GET", f"/api/v1/sessions/{session_id}")
    assert current.status_code == 200
    assert current.json()["status"] == "closed"


def _set_schedule_start_end(
    factory: sessionmaker[Session], *, start: time, end: time
) -> None:
    with factory.begin() as session:
        schedule = session.scalars(select(PracticumSchedule)).one()
        schedule.start_time = start
        schedule.end_time = end


def _outside_window_start(local_now: datetime) -> time:
    """Pick a same-day start time guaranteed outside the [start, start+15m] window."""
    two_hours = timedelta(hours=2)
    if local_now.time() >= time(2, 0):
        return (local_now - two_hours).time()
    return (local_now + two_hours).time()


def test_manual_open_outside_auto_window_yields_manual_override(
    api_database: sessionmaker[Session],
) -> None:
    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    _set_schedule_start_end(
        api_database, start=_outside_window_start(local_now), end=time(23, 59)
    )
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert opened.status_code == 201, opened.text
    body = opened.json()
    assert body["status"] == "manual_override"

    with api_database() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "attendance_session.opened",
                AuditLog.entity_id == UUID(body["id"]),
            )
        )
        assert audit is not None
        assert audit.after_state is not None
        assert audit.after_state["status"] == "manual_override"
        assert audit.after_state["is_override"] is True


def test_manual_open_inside_auto_window_yields_active(
    api_database: sessionmaker[Session],
) -> None:
    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_local = max(midnight, local_now - timedelta(minutes=5))
    _set_schedule_start_end(api_database, start=start_local.time(), end=time(23, 59))
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert opened.status_code == 201, opened.text
    body = opened.json()
    assert body["status"] == "active"

    with api_database() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "attendance_session.opened",
                AuditLog.entity_id == UUID(body["id"]),
            )
        )
        assert audit is not None
        assert audit.after_state is not None
        assert audit.after_state["is_override"] is False


def test_duplicate_open_on_manual_override_conflicts(
    api_database: sessionmaker[Session],
) -> None:
    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    _set_schedule_start_end(
        api_database, start=_outside_window_start(local_now), end=time(23, 59)
    )
    first = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert first.status_code == 201
    assert first.json()["status"] == "manual_override"

    duplicate = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "session_already_active"


def test_close_manual_override_session_audits_before_state(
    api_database: sessionmaker[Session],
) -> None:
    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    _set_schedule_start_end(
        api_database, start=_outside_window_start(local_now), end=time(23, 59)
    )
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    session_id = opened.json()["id"]
    closed = request("POST", f"/api/v1/sessions/{session_id}/close")
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"

    with api_database() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "attendance_session.closed",
                AuditLog.entity_id == UUID(session_id),
            )
        )
        assert audit is not None
        assert audit.before_state == {"status": "manual_override"}


def test_list_sessions_filters_manual_override(
    api_database: sessionmaker[Session],
) -> None:
    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    _set_schedule_start_end(
        api_database, start=_outside_window_start(local_now), end=time(23, 59)
    )
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert opened.status_code == 201

    filtered = request("GET", "/api/v1/sessions?status=manual_override")
    assert filtered.status_code == 200
    assert [item["id"] for item in filtered.json()["items"]] == [opened.json()["id"]]
    active_only = request("GET", "/api/v1/sessions?status=active")
    assert active_only.status_code == 200
    assert active_only.json()["items"] == []


def test_opening_preference_roundtrip_and_validation(
    api_database: sessionmaker[Session],
) -> None:
    current = request("GET", "/api/v1/sessions/opening-preference")
    assert current.status_code == 200
    assert current.json()["opening_mode"] == "manual"

    invalid = request(
        "PUT", "/api/v1/sessions/opening-preference", {"opening_mode": "nightly"}
    )
    assert invalid.status_code == 422

    updated = request(
        "PUT", "/api/v1/sessions/opening-preference", {"opening_mode": "automatic"}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["opening_mode"] == "automatic"
    assert updated.json()["updated_at"] is not None

    with api_database() as session:
        teacher = session.get(User, UUID(int=43))
        assert teacher is not None
        assert teacher.opening_mode == "automatic"
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "teacher.opening_mode_updated",
                AuditLog.entity_id == teacher.id,
            )
        )
        assert audit is not None
        assert audit.before_state == {"opening_mode": "manual"}
        assert audit.after_state == {"opening_mode": "automatic"}

    # The preference is per-teacher: the admin still sees their own default.
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=ADMIN_ID,
        email="admin@example.test",
        full_name="Test Admin",
        roles=frozenset({RoleCode.ADMIN}),
    )
    try:
        admin_preference = request("GET", "/api/v1/sessions/opening-preference")
    finally:
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            id=UUID(int=43),
            email="teacher@example.test",
            full_name="Test Teacher",
            roles=frozenset({RoleCode.TEACHER}),
        )
    assert admin_preference.status_code == 200
    assert admin_preference.json()["opening_mode"] == "manual"


def test_teacher_cannot_open_other_teachers_schedule(
    api_database: sessionmaker[Session],
) -> None:
    with api_database.begin() as session:
        other_teacher = User(
            email="other-teacher@example.test",
            full_name="Other Teacher",
            password_hash="unused-test-hash",
        )
        session.add(other_teacher)
        session.flush()
        schedule = session.scalars(select(PracticumSchedule)).one()
        schedule.teacher_user_id = other_teacher.id

    denied = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert denied.status_code == 404
    assert denied.json()["error"]["code"] == "schedule_not_found"


def test_worker_opens_only_automatic_teachers_and_closes_both_statuses(
    api_database: sessionmaker[Session],
) -> None:
    policy = {
        "mode": "manual",
        "auto_open_minutes_before": 0,
        "auto_open_minutes_after": 15,
        "default_grace_period_minutes": 12,
    }
    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_local = max(midnight, local_now - timedelta(minutes=5))
    end_local = local_now + timedelta(hours=2)
    end_time = (
        end_local.time() if end_local.date() == local_now.date() else time(23, 59)
    )
    with api_database.begin() as session:
        teacher = session.get(User, UUID(int=43))
        assert teacher is not None
        teacher.opening_mode = "automatic"
        manual_teacher = User(
            email="manual-teacher@example.test",
            full_name="Manual Teacher",
            password_hash="unused-test-hash",
        )
        session.add(manual_teacher)
        session.flush()
        assert manual_teacher.opening_mode == "manual"
        schedule = session.scalars(select(PracticumSchedule)).one()
        schedule.start_time = start_local.time()
        schedule.end_time = end_time
        manual_schedule = PracticumSchedule(
            class_id=schedule.class_id,
            laboratory_id=schedule.laboratory_id,
            teacher_user_id=manual_teacher.id,
            subject="Manual Practicum",
            weekday=local_now.weekday(),
            start_time=start_local.time(),
            end_time=end_time,
            timezone_name="Asia/Jakarta",
            effective_from=local_now.date(),
            effective_through=local_now.date(),
        )
        session.add(manual_schedule)

    with api_database() as session:
        assert auto_open_due_sessions(session, policy=policy) == 1
        sessions = session.scalars(select(AttendanceSession)).all()
        assert len(sessions) == 1
        assert sessions[0].opened_by_user_id is None

    # A manual-override session expires exactly like an active one.
    with api_database.begin() as session:
        attendance_session = session.scalars(select(AttendanceSession)).one()
        attendance_session.status = "manual_override"
        running_schedule = session.get(
            PracticumSchedule, attendance_session.practicum_schedule_id
        )
        assert running_schedule is not None
        # Keep start < end while moving the recurring end into the past:
        # opening two days ago makes yesterday's end time already expired.
        candidate_end = (local_now + timedelta(minutes=30)).time()
        running_schedule.end_time = (
            candidate_end
            if candidate_end > running_schedule.start_time
            else time(23, 59)
        )
        attendance_session.opened_at = datetime.now(UTC) - timedelta(days=2)

    with api_database() as session:
        assert close_expired_sessions(session) == 1
        attendance_session = session.scalars(select(AttendanceSession)).one()
        assert attendance_session.status == "closed"
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "attendance_session.closed_automatically"
            )
        )
        assert audit is not None
        assert audit.before_state == {"status": "manual_override"}


def test_manual_open_rejects_empty_class_roster(
    api_database: sessionmaker[Session],
) -> None:
    practicum_schedule_id = schedule_id(api_database)
    with api_database.begin() as session:
        schedule = session.get(PracticumSchedule, practicum_schedule_id)
        assert schedule is not None
        empty_class = SchoolClass(
            code="X-EMPTY",
            name="Kelas Kosong",
            grade=10,
            academic_year="2026-2027",
        )
        session.add(empty_class)
        session.flush()
        schedule.class_id = empty_class.id
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(practicum_schedule_id)},
    )
    assert opened.status_code == 422
    assert opened.json()["error"]["code"] == "empty_class_roster"
    with api_database() as session:
        assert session.scalars(select(AttendanceSession)).all() == []


def test_attendance_list_returns_final_records_with_filters(
    api_database: sessionmaker[Session],
) -> None:
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert opened.status_code == 201, opened.text
    session_id = opened.json()["id"]
    roster = request("GET", f"/api/v1/sessions/{session_id}/roster")
    assert roster.status_code == 200
    student_id = roster.json()[0]["student_id"]
    marked = request(
        "POST",
        f"/api/v1/attendance/sessions/{session_id}/manual-marks",
        {"student_id": student_id, "status": "present"},
    )
    assert marked.status_code == 201, marked.text

    listed = request("GET", "/api/v1/attendance")
    assert listed.status_code == 200
    body = listed.json()
    assert body["pagination"]["total"] == 1
    assert body["items"][0]["session_id"] == session_id
    assert body["items"][0]["student_id"] == student_id
    assert body["items"][0]["status"] == "present"
    assert body["items"][0]["source"] == "manual"

    filtered = request(
        "GET", "/api/v1/attendance", params={"student_id": str(UUID(int=999))}
    )
    assert filtered.status_code == 200
    assert filtered.json()["pagination"]["total"] == 0

    scoped = request("GET", "/api/v1/attendance", params={"session_id": session_id})
    assert scoped.status_code == 200
    assert scoped.json()["pagination"]["total"] == 1


def test_openable_schedules_hide_running_session(
    api_database: sessionmaker[Session],
) -> None:
    before = request("GET", "/api/v1/sessions/openable-schedules")
    assert before.status_code == 200
    assert [item["id"] for item in before.json()] == [str(schedule_id(api_database))]
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(schedule_id(api_database))},
    )
    assert opened.status_code == 201, opened.text
    after = request("GET", "/api/v1/sessions/openable-schedules")
    assert after.status_code == 200
    assert after.json() == []


def test_list_sessions_pagination_stable_on_identical_opened_at(
    api_database: sessionmaker[Session],
) -> None:
    """Identical opened_at values must not duplicate/drop rows across pages.

    The auto-open worker stamps one ``current_time`` for a whole sweep, so
    ties are routine, not theoretical. The ``id`` tiebreaker keeps page
    boundaries deterministic.
    """
    first_schedule_id = schedule_id(api_database)
    with api_database.begin() as session:
        existing = session.scalars(select(PracticumSchedule)).one()
        extra = PracticumSchedule(
            class_id=existing.class_id,
            laboratory_id=existing.laboratory_id,
            teacher_user_id=existing.teacher_user_id,
            subject="Praktikum Kedua",
            weekday=existing.weekday,
            start_time=existing.start_time,
            end_time=existing.end_time,
            timezone_name=existing.timezone_name,
            effective_from=existing.effective_from,
            effective_through=existing.effective_through,
        )
        session.add(extra)
        session.flush()
        extra_id = extra.id
    first = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(first_schedule_id)},
    )
    assert first.status_code == 201, first.text
    second = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(extra_id)},
    )
    assert second.status_code == 201, second.text
    frozen = datetime.now(UTC)
    with api_database.begin() as session:
        for row in session.scalars(select(AttendanceSession)).all():
            row.opened_at = frozen
    page_one = request("GET", "/api/v1/sessions", params={"limit": "1", "offset": "0"})
    page_two = request("GET", "/api/v1/sessions", params={"limit": "1", "offset": "1"})
    assert page_one.status_code == 200
    assert page_two.status_code == 200
    first_id = page_one.json()["items"][0]["id"]
    second_id = page_two.json()["items"][0]["id"]
    assert first_id != second_id
    assert {first_id, second_id} == {first.json()["id"], second.json()["id"]}


def test_concurrent_open_blocked_by_partial_unique_index(
    api_database: sessionmaker[Session],
) -> None:
    """Race guard: SELECT-then-INSERT alone is not enough.

    Two concurrent open requests can both pass the SELECT guard; the
    partial unique index ``uq_attendance_sessions_active_schedule``
    must reject the second INSERT at the database. This test inserts
    directly (bypassing the API guard) to prove the index holds on the
    configured backend, then checks the API still answers 409 and that
    closing releases the index so reopen works.
    """
    practicum_schedule_id = schedule_id(api_database)
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(practicum_schedule_id)},
    )
    assert opened.status_code == 201, opened.text
    session_id = opened.json()["id"]

    with pytest.raises(IntegrityError):
        with api_database.begin() as session:
            session.add(
                AttendanceSession(
                    practicum_schedule_id=practicum_schedule_id,
                    opened_by_user_id=UUID(int=43),
                    status="active",
                    opened_at=datetime.now(UTC),
                    grace_period_minutes=15,
                )
            )

    duplicate = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(practicum_schedule_id)},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "session_already_active"

    closed = request("POST", f"/api/v1/sessions/{session_id}/close")
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"

    reopened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(practicum_schedule_id)},
    )
    assert reopened.status_code == 201, reopened.text


def _open_running_session(api_database: sessionmaker[Session]) -> str:
    practicum_schedule_id = schedule_id(api_database)
    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    with api_database.begin() as session:
        schedule = session.scalars(select(PracticumSchedule)).one()
        schedule.start_time = max(midnight, local_now - timedelta(minutes=5)).time()
        schedule.end_time = time(23, 59)
    opened = request(
        "POST",
        "/api/v1/sessions",
        {"practicum_schedule_id": str(practicum_schedule_id)},
    )
    assert opened.status_code == 201
    return str(opened.json()["id"])


def _set_principal(
    user_id: UUID, roles: frozenset[RoleCode], extra: frozenset[Permission]
) -> None:
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=user_id,
        email=f"user{user_id.int}@example.test",
        full_name="Test Principal",
        roles=roles,
        extra_permissions=extra,
    )


def test_laborant_monitor_role_can_read_session_detail_and_roster(
    api_database: sessionmaker[Session],
) -> None:
    session_id = _open_running_session(api_database)
    laboran_id = UUID(int=77)
    with api_database.begin() as session:
        laboratory = session.scalars(select(Laboratory)).one()
        session.add(
            User(
                id=laboran_id,
                email="laboran@example.test",
                full_name="Test Laboran",
                password_hash="unused-test-hash",
            )
        )
        session.flush()
        session.add(
            LaborantLabAssignment(user_id=laboran_id, laboratory_id=laboratory.id)
        )

    _set_principal(
        laboran_id, frozenset({RoleCode.LABORANT}), frozenset({Permission.SESSION_VIEW})
    )
    detail = request("GET", f"/api/v1/sessions/{session_id}")
    assert detail.status_code == 200
    roster = request("GET", f"/api/v1/sessions/{session_id}/roster")
    assert roster.status_code == 200
    assert len(roster.json()) == 2

    _set_principal(laboran_id, frozenset({RoleCode.LABORANT}), frozenset())
    assert request("GET", f"/api/v1/sessions/{session_id}").status_code == 403
    assert request("GET", f"/api/v1/sessions/{session_id}/roster").status_code == 403


def test_laborant_outside_lab_assignment_cannot_read_session(
    api_database: sessionmaker[Session],
) -> None:
    session_id = _open_running_session(api_database)
    laboran_id = UUID(int=78)
    with api_database.begin() as session:
        session.add(
            User(
                id=laboran_id,
                email="laboran2@example.test",
                full_name="Test Laboran Dua",
                password_hash="unused-test-hash",
            )
        )
        session.flush()
        other_lab = Laboratory(code="LAB-99", name="Lab Lain")
        session.add(other_lab)
        session.flush()
        session.add(
            LaborantLabAssignment(user_id=laboran_id, laboratory_id=other_lab.id)
        )
    _set_principal(
        laboran_id, frozenset({RoleCode.LABORANT}), frozenset({Permission.SESSION_VIEW})
    )
    assert request("GET", f"/api/v1/sessions/{session_id}").status_code == 404
