from __future__ import annotations

import asyncio
import os
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from itertools import count
from threading import Barrier, Event
from time import monotonic, sleep
from typing import Self, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import Connection, Engine, create_engine, event, func, select, text
from sqlalchemy.engine.interfaces import DBAPICursor, ExecutionContext
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema

from presensi_api.api.security import scope as security_scope
from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.roles import AuthenticatedUser, Permission, RoleCode
from presensi_api.api.security.scope import ensure_schedule_operate
from presensi_api.api.v1.routers import sessions as sessions_router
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
    TeacherClassAssignment,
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
def api_database(
    request: pytest.FixtureRequest,
) -> Generator[sessionmaker[Session], None, None]:
    namespace_engine = None
    schema = f"staged_session_{uuid4().hex}"
    if getattr(request, "param", None) == "postgresql":
        # Use the existing CI secret for disposable PostgreSQL tests.
        url = os.getenv("PRESENSI_TEST_ENROLLMENT_POSTGRES_URL")
        if not url:
            pytest.skip("Disposable PostgreSQL test URL was not configured")
        namespace_engine = create_engine(url)
        with namespace_engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    else:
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
    try:
        yield factory
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        if namespace_engine is not None:
            with namespace_engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
            namespace_engine.dispose()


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


@pytest.mark.parametrize("api_database", ["postgresql"], indirect=True)
def test_two_concurrent_manual_closes_share_one_timestamp_and_audit(
    api_database: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    schedule = schedule_id(api_database)
    opened_at = datetime(2026, 10, 6, 5, tzinfo=UTC)
    closed_at = opened_at + timedelta(minutes=1)
    with api_database.begin() as db:
        attendance_session = AttendanceSession(
            practicum_schedule_id=schedule,
            status="active",
            opened_by_user_id=UUID(int=43),
            opened_at=opened_at,
            grace_period_minutes=15,
        )
        db.add(attendance_session)
        db.flush()
        session_id = attendance_session.id

    timestamps = count()

    class Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls.fromtimestamp(closed_at.timestamp() + next(timestamps), tz)

    monkeypatch.setattr(sessions_router, "datetime", Clock)
    display_notifications: list[UUID] = []
    monkeypatch.setattr(
        sessions_router,
        "notify_display_changed",
        display_notifications.append,
    )
    approved = Barrier(2)

    def check_scope_together(
        session: Session, principal: AuthenticatedUser, schedule: PracticumSchedule
    ) -> None:
        ensure_schedule_operate(session, principal, schedule)
        # Both requests have read the same initial state before either acts.
        approved.wait(timeout=15)

    monkeypatch.setattr(
        sessions_router, "ensure_schedule_operate", check_scope_together
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(request, "POST", f"/api/v1/sessions/{session_id}/close")
            for _ in range(2)
        ]
        responses = [item.result(timeout=30) for item in futures]
    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json()["status"] for response in responses] == ["closed", "closed"]
    returned_times = [datetime.fromisoformat(r.json()["closed_at"]) for r in responses]
    assert returned_times[0] == returned_times[1]
    assert returned_times[0] in (closed_at, closed_at + timedelta(seconds=1))
    assert len(display_notifications) == 1
    with api_database() as db:
        manual_audits = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_id == session_id,
                AuditLog.action == "attendance_session.closed",
            )
        ).all()
        assert len(manual_audits) == 1
        saved = db.get(AttendanceSession, session_id)
        assert saved is not None
        assert saved.closed_at == returned_times[0]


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
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls.fromtimestamp(closed_at.timestamp(), tz)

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


@pytest.mark.parametrize("api_database", ["sqlite", "postgresql"], indirect=True)
@pytest.mark.parametrize("roster_state", ["empty", "inactive"])
def test_openable_menu_and_manual_open_agree_on_active_roster(
    api_database: sessionmaker[Session], roster_state: str
) -> None:
    practicum_schedule_id = schedule_id(api_database)
    with api_database.begin() as session:
        schedule = session.get(PracticumSchedule, practicum_schedule_id)
        students = session.scalars(select(Student).order_by(Student.id)).all()
        assert schedule is not None and students
        school_class_id = schedule.class_id
        if roster_state == "empty":
            empty_class = SchoolClass(
                code="X-EMPTY",
                name="Kelas Kosong",
                grade=10,
                academic_year="2026-2027",
            )
            session.add(empty_class)
            session.flush()
            schedule.class_id = empty_class.id
            school_class_id = empty_class.id
        else:
            for student in students:
                student.is_active = False
        student_id = students[0].id

    menu = request("GET", "/api/v1/sessions/openable-schedules")
    assert menu.status_code == 200, menu.text
    assert menu.json() == []
    path = "/api/v1/sessions"
    payload: dict[str, object] = {"practicum_schedule_id": str(practicum_schedule_id)}
    rejected = request("POST", path, payload)
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["error"]["code"] == "empty_class_roster"
    with api_database.begin() as session:
        assert session.scalars(select(AttendanceSession)).all() == []
        if roster_state == "empty":
            session.add(ClassStudent(class_id=school_class_id, student_id=student_id))
        else:
            selected_student = session.get(Student, student_id)
            assert selected_student is not None
            selected_student.is_active = True

    menu = request("GET", "/api/v1/sessions/openable-schedules")
    assert menu.status_code == 200, menu.text
    assert [row["id"] for row in menu.json()] == [str(practicum_schedule_id)]
    opened = request("POST", path, payload)
    assert opened.status_code == 201, opened.text
    assert opened.json()["student_count"] == 1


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


@pytest.mark.parametrize("api_database", ["sqlite", "postgresql"], indirect=True)
def test_open_choice_matches_owner_and_current_substitute(
    api_database: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The authorization assertions should not depend on the CI clock passing
    # either schedule's end or on different UTC and Jakarta calendar dates.
    fixed_now = datetime(2026, 12, 2, 5, tzinfo=UTC)
    school_day = fixed_now.astimezone(ZoneInfo("Asia/Jakarta")).date()

    class Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls.fromtimestamp(fixed_now.timestamp(), tz)

    class AssignmentDate(date):
        @classmethod
        def today(cls) -> Self:
            return cls.fromordinal(school_day.toordinal())

    monkeypatch.setattr(sessions_router, "datetime", Clock)
    monkeypatch.setattr(security_scope, "date", AssignmentDate)
    owner_id = schedule_id(api_database)
    substitute_id = UUID(int=43)
    other_teacher_id = UUID(int=45)
    with api_database.begin() as session:
        owned = session.get(PracticumSchedule, owner_id)
        assert owned is not None
        owned.weekday = school_day.weekday()
        owned.effective_from = school_day
        owned.effective_through = school_day
        owned.end_time = time(23, 58)
        session.add(
            User(
                id=other_teacher_id,
                email="replacement-target@example.test",
                full_name="Scheduled Teacher",
                password_hash="unused-test-hash",
            )
        )
        session.flush()
        other = PracticumSchedule(
            class_id=owned.class_id,
            laboratory_id=owned.laboratory_id,
            teacher_user_id=other_teacher_id,
            subject="Jadwal guru lain",
            weekday=owned.weekday,
            start_time=owned.end_time,
            end_time=time(23, 59),
            timezone_name=owned.timezone_name,
            effective_from=owned.effective_from,
            effective_through=owned.effective_through,
        )
        session.add(other)
        session.flush()
        other_id = other.id
        class_id = owned.class_id
        session.add(TeacherClassAssignment(user_id=substitute_id, class_id=class_id))

    def open_choices() -> set[str]:
        menu = request("GET", "/api/v1/sessions/openable-schedules")
        assert menu.status_code == 200, menu.text
        return {item["id"] for item in menu.json()}

    # A normal class assignment is not a substitute assignment; the owner's
    # own schedule remains an actionable choice without changing read scope.
    assert open_choices() == {str(owner_id)}
    with api_database.begin() as session:
        assignment = session.get(TeacherClassAssignment, (substitute_id, class_id))
        assert assignment is not None
        assignment.is_substitute = True
        assignment.starts_on = school_day + timedelta(days=2)
    assert open_choices() == {str(owner_id)}

    with api_database.begin() as session:
        assignment = session.get(TeacherClassAssignment, (substitute_id, class_id))
        assert assignment is not None
        assignment.starts_on = school_day - timedelta(days=2)
        assignment.ends_on = school_day + timedelta(days=2)
    assert open_choices() == {str(owner_id), str(other_id)}
    opened = request(
        "POST", "/api/v1/sessions", {"practicum_schedule_id": str(other_id)}
    )
    assert opened.status_code == 201, opened.text
    assert opened.json()["student_count"] == 2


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


def test_laborant_open_choices_depend_on_assigned_operator_permission(
    api_database: sessionmaker[Session],
) -> None:
    laborant_id = UUID(int=77)
    scheduled_id = schedule_id(api_database)
    with api_database.begin() as session:
        schedule = session.get(PracticumSchedule, scheduled_id)
        assert schedule is not None
        session.add(
            User(
                id=laborant_id,
                email="open-choices-laborant@example.test",
                full_name="Test Lab Operator",
                password_hash="unused-test-hash",
            )
        )
        session.flush()
        session.add(
            LaborantLabAssignment(
                user_id=laborant_id, laboratory_id=schedule.laboratory_id
            )
        )
    role = frozenset({RoleCode.LABORANT})
    _set_principal(laborant_id, role, frozenset({Permission.SESSION_VIEW}))
    path = "/api/v1/sessions/openable-schedules"
    no_choices = request("GET", path)
    assert no_choices.status_code == 200, no_choices.text
    assert no_choices.json() == []

    _set_principal(
        laborant_id,
        role,
        frozenset({Permission.SESSION_VIEW, Permission.SESSION_OPERATE}),
    )
    choices = request("GET", path)
    assert choices.status_code == 200, choices.text
    assert [item["id"] for item in choices.json()] == [str(scheduled_id)]
    opened = request(
        "POST", "/api/v1/sessions", {"practicum_schedule_id": str(scheduled_id)}
    )
    assert opened.status_code == 201, opened.text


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


@pytest.mark.parametrize("api_database", ["postgresql"], indirect=True)
@pytest.mark.parametrize("opener", ["manual", "automatic"])
def test_schedule_archive_prevents_concurrent_session_open(
    api_database: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    opener: str,
) -> None:
    when = datetime(2026, 11, 30, 6, tzinfo=UTC)
    local = when.astimezone(ZoneInfo("Asia/Jakarta"))
    sid = schedule_id(api_database)

    class Clock:
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            assert tz is UTC
            return when

    monkeypatch.setattr(sessions_router, "datetime", Clock)
    with api_database.begin() as db:
        schedule = db.get(PracticumSchedule, sid)
        teacher = db.get(User, UUID(int=43))
        assert schedule is not None and teacher is not None
        schedule.start_time = local.time()
        schedule.end_time = (local + timedelta(hours=1)).time()
        schedule.weekday = local.weekday()
        schedule.effective_from = local.date() - timedelta(days=7)
        schedule.effective_through = local.date()
        teacher.opening_mode = "automatic"
        db.add(
            AttendanceSession(
                practicum_schedule_id=sid,
                status="closed",
                opened_at=when - timedelta(days=7),
                closed_at=when - timedelta(days=7) + timedelta(hours=1),
            )
        )

    def attempt_open() -> tuple[int, str]:
        if opener == "automatic":
            with api_database() as db:
                created = auto_open_due_sessions(
                    db,
                    now=when,
                    policy={
                        "auto_open_minutes_before": 0,
                        "auto_open_minutes_after": 15,
                        "default_grace_period_minutes": 15,
                    },
                )
            return created, "worker"
        response = request(
            "POST", "/api/v1/sessions", {"practicum_schedule_id": str(sid)}
        )
        return response.status_code, response.json().get("error", {}).get("code", "")

    engine = cast(Engine, api_database.kw["bind"])
    archive_pending = Event()
    allow_archive_commit = Event()
    opener_query = Event()
    opener_pid: int | None = None

    def pause_before_commit(
        _connection: Connection,
        _cursor: DBAPICursor,
        statement: str,
        _parameters: object,
        _context: ExecutionContext | None,
        _executemany: bool,
    ) -> None:
        if statement.startswith("UPDATE practicum_schedules SET is_active"):
            archive_pending.set()
            assert allow_archive_commit.wait(10)

    def see_open_query(
        connection: Connection,
        _cursor: DBAPICursor,
        statement: str,
        _parameters: object,
        _context: ExecutionContext | None,
        _executemany: bool,
    ) -> None:
        nonlocal opener_pid
        if archive_pending.is_set() and "FROM practicum_schedules" in statement:
            driver = connection.connection.driver_connection
            assert driver is not None
            opener_pid = driver.info.backend_pid
            opener_query.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        event.listen(engine, "after_cursor_execute", pause_before_commit)
        event.listen(engine, "before_cursor_execute", see_open_query)
        try:
            archived = pool.submit(request, "DELETE", f"/api/v1/schedules/{sid}")
            try:
                assert archive_pending.wait(5)
                opened = pool.submit(attempt_open)
                assert opener_query.wait(5)
                assert opener_pid is not None
                deadline = monotonic() + 5
                with engine.connect() as observer:
                    while not opened.done():
                        if observer.scalar(
                            text("SELECT cardinality(pg_blocking_pids(:pid))"),
                            {"pid": opener_pid},
                        ):
                            break
                        if monotonic() >= deadline:
                            pytest.fail("opener did not finish or wait for the archive")
                        sleep(0.01)
            finally:
                allow_archive_commit.set()
            archive_response = archived.result(timeout=5)
            open_result = opened.result(timeout=5)
        finally:
            event.remove(engine, "after_cursor_execute", pause_before_commit)
            event.remove(engine, "before_cursor_execute", see_open_query)

    assert archive_response.status_code == 200, archive_response.text
    assert archive_response.json()["action"] == "archived"
    expected = (0, "worker") if opener == "automatic" else (404, "schedule_not_found")
    assert open_result == expected
    with api_database() as db:
        entries = db.scalars(select(AttendanceSession)).all()
        assert len(entries) == 1 and entries[0].status == "closed"


@pytest.mark.parametrize("api_database", ["postgresql"], indirect=True)
def test_schedule_archive_still_refuses_after_concurrent_open_commits(
    api_database: sessionmaker[Session],
) -> None:
    sid = schedule_id(api_database)
    engine = cast(Engine, api_database.kw["bind"])
    session_inserted = Event()
    allow_open_commit = Event()
    archive_query = Event()
    archive_pid: int | None = None

    def pause_after_session_insert(
        _connection: Connection,
        _cursor: DBAPICursor,
        statement: str,
        _parameters: object,
        _context: ExecutionContext | None,
        _executemany: bool,
    ) -> None:
        if statement.startswith("INSERT INTO attendance_sessions"):
            session_inserted.set()
            assert allow_open_commit.wait(10)

    def see_archive_query(
        connection: Connection,
        _cursor: DBAPICursor,
        statement: str,
        _parameters: object,
        _context: ExecutionContext | None,
        _executemany: bool,
    ) -> None:
        nonlocal archive_pid
        if "FROM practicum_schedules" in statement and "FOR UPDATE" in statement:
            driver = connection.connection.driver_connection
            assert driver is not None
            archive_pid = driver.info.backend_pid
            archive_query.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        event.listen(engine, "after_cursor_execute", pause_after_session_insert)
        event.listen(engine, "before_cursor_execute", see_archive_query)
        try:
            opening = pool.submit(
                request, "POST", "/api/v1/sessions", {"practicum_schedule_id": str(sid)}
            )
            try:
                assert session_inserted.wait(5)
                archiving = pool.submit(request, "DELETE", f"/api/v1/schedules/{sid}")
                assert archive_query.wait(5)
                assert archive_pid is not None
                deadline = monotonic() + 5
                with engine.connect() as observer:
                    while not observer.scalar(
                        text("SELECT cardinality(pg_blocking_pids(:pid))"),
                        {"pid": archive_pid},
                    ):
                        if archiving.done() or monotonic() >= deadline:
                            pytest.fail("archive did not wait for open")
                        sleep(0.01)
            finally:
                allow_open_commit.set()
            opened = opening.result(timeout=5)
            archived = archiving.result(timeout=5)
        finally:
            event.remove(engine, "after_cursor_execute", pause_after_session_insert)
            event.remove(engine, "before_cursor_execute", see_archive_query)

    assert opened.status_code == 201, opened.text
    assert archived.status_code == 409, archived.text
    assert archived.json()["error"]["code"] == "schedule_has_active_session"
    with api_database() as db:
        stored = db.get(PracticumSchedule, sid)
        assert stored is not None and stored.is_active


@pytest.mark.parametrize("api_database", ["postgresql"], indirect=True)
def test_manual_and_automatic_open_still_create_only_one_running_session(
    api_database: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    when = datetime(2026, 11, 30, 6, tzinfo=UTC)
    local = when.astimezone(ZoneInfo("Asia/Jakarta"))
    sid = schedule_id(api_database)

    class Clock:
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            assert tz is UTC
            return when

    monkeypatch.setattr(sessions_router, "datetime", Clock)
    with api_database.begin() as db:
        schedule = db.get(PracticumSchedule, sid)
        teacher = db.get(User, UUID(int=43))
        assert schedule is not None and teacher is not None
        schedule.start_time = local.time()
        schedule.end_time = (local + timedelta(hours=1)).time()
        schedule.weekday = local.weekday()
        schedule.effective_from = local.date()
        schedule.effective_through = local.date()
        teacher.opening_mode = "automatic"

    def worker_open() -> int:
        with api_database() as db:
            return auto_open_due_sessions(
                db,
                now=when,
                policy={
                    "auto_open_minutes_before": 0,
                    "auto_open_minutes_after": 15,
                    "default_grace_period_minutes": 15,
                },
            )

    both_past_precheck = Barrier(2)
    engine = cast(Engine, api_database.kw["bind"])

    def wait_for_both_inserts(
        _connection: Connection,
        _cursor: DBAPICursor,
        statement: str,
        _parameters: object,
        _context: ExecutionContext | None,
        _executemany: bool,
    ) -> None:
        if statement.startswith("INSERT INTO attendance_sessions"):
            both_past_precheck.wait(5)

    event.listen(engine, "before_cursor_execute", wait_for_both_inserts)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            automatic = pool.submit(worker_open)
            manual = pool.submit(
                request, "POST", "/api/v1/sessions", {"practicum_schedule_id": str(sid)}
            )
            response = manual.result(timeout=10)
            worker_count = automatic.result(timeout=10)
    finally:
        event.remove(engine, "before_cursor_execute", wait_for_both_inserts)

    assert (response.status_code, worker_count) in {(201, 0), (409, 1)}
    if response.status_code == 409:
        assert response.json()["error"]["code"] == "session_already_active"
    with api_database() as db:
        running = db.scalars(select(AttendanceSession)).one()
        assert running.status == "active"
        assert len(db.scalars(select(SessionStudent)).all()) == 2
        assert len(db.scalars(select(AuditLog)).all()) == 1
