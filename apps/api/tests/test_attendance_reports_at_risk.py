from __future__ import annotations

import asyncio
import os
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from threading import Barrier
from typing import cast
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import Connection, Engine, create_engine, event, select
from sqlalchemy.engine.interfaces import DBAPICursor, ExecutionContext
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.roles import AuthenticatedUser, Permission, RoleCode
from presensi_api.api.v1.routers import reports
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AttendanceRecord,
    AttendanceSession,
    AuditLog,
    EwsFollowUp,
    Laboratory,
    PracticumSchedule,
    RuntimeConfigurationVersion,
    SchoolClass,
    SessionStudent,
    Student,
    User,
)
from presensi_api.db.session import get_db_session
from presensi_api.main import app
from presensi_api.runtime_configuration import AT_RISK_POLICY_SCOPE

ADMIN_ID = UUID("00000000-0000-0000-0000-000000000001")
TEACHER_A_ID = UUID("00000000-0000-0000-0000-000000000002")
TEACHER_B_ID = UUID("00000000-0000-0000-0000-000000000003")
LABORANT_ID = UUID("00000000-0000-0000-0000-000000000004")
STUDENT_A1_ID = UUID("00000000-0000-0000-0000-000000000011")
STUDENT_A2_ID = UUID("00000000-0000-0000-0000-000000000012")
STUDENT_A3_ID = UUID("00000000-0000-0000-0000-000000000013")
STUDENT_B1_ID = UUID("00000000-0000-0000-0000-000000000014")
CLASS_A_ID = UUID("00000000-0000-0000-0000-000000000021")
CLASS_B_ID = UUID("00000000-0000-0000-0000-000000000022")
LAB_A_ID = UUID("00000000-0000-0000-0000-000000000031")
LAB_B_ID = UUID("00000000-0000-0000-0000-000000000032")
SCHEDULE_A_ID = UUID("00000000-0000-0000-0000-000000000041")
SCHEDULE_B_ID = UUID("00000000-0000-0000-0000-000000000042")


@pytest.fixture
def at_risk_database(
    request: pytest.FixtureRequest,
) -> Generator[dict[str, object], None, None]:
    namespace_engine = None
    schema = f"staged_ews_{uuid4().hex}"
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
    now = datetime.now(UTC).replace(microsecond=0)

    def closed_session(
        db: Session, session_id: UUID, schedule_id: UUID, opened: datetime
    ) -> AttendanceSession:
        item = AttendanceSession(
            id=session_id,
            practicum_schedule_id=schedule_id,
            opened_by_user_id=TEACHER_A_ID,
            status="closed",
            opened_at=opened,
            closed_at=opened + timedelta(hours=1),
            grace_period_minutes=15,
        )
        db.add(item)
        return item

    def roster(
        db: Session, session_id: UUID, student_id: UUID, number: str, name: str
    ) -> None:
        db.add(
            SessionStudent(
                session_id=session_id,
                student_id=student_id,
                student_number_snapshot=number,
                full_name_snapshot=name,
            )
        )

    def mark(
        db: Session,
        session_id: UUID,
        student_id: UUID,
        status: str,
        recorded_at: datetime,
    ) -> None:
        db.add(
            AttendanceRecord(
                session_id=session_id,
                student_id=student_id,
                status=status,
                source="manual",
                recorded_at=recorded_at,
            )
        )

    with factory.begin() as db:
        db.add_all(
            [
                User(
                    id=ADMIN_ID,
                    email="admin@example.test",
                    full_name="Test Admin",
                    password_hash="test-hash",
                ),
                User(
                    id=TEACHER_A_ID,
                    email="teacher-a@example.test",
                    full_name="Teacher A",
                    password_hash="test-hash",
                ),
                User(
                    id=TEACHER_B_ID,
                    email="teacher-b@example.test",
                    full_name="Teacher B",
                    password_hash="test-hash",
                ),
                Student(id=STUDENT_A1_ID, student_number="S-A1", full_name="Siswa A1"),
                Student(id=STUDENT_A2_ID, student_number="S-A2", full_name="Siswa A2"),
                Student(id=STUDENT_A3_ID, student_number="S-A3", full_name="Siswa A3"),
                Student(id=STUDENT_B1_ID, student_number="S-B1", full_name="Siswa B1"),
                SchoolClass(
                    id=CLASS_A_ID,
                    code="X-A",
                    name="Class A",
                    grade=10,
                    academic_year="2026-2027",
                ),
                SchoolClass(
                    id=CLASS_B_ID,
                    code="X-B",
                    name="Class B",
                    grade=10,
                    academic_year="2026-2027",
                ),
                Laboratory(id=LAB_A_ID, code="LAB-A", name="Lab A"),
                Laboratory(id=LAB_B_ID, code="LAB-B", name="Lab B"),
            ]
        )
        db.flush()
        db.add_all(
            [
                PracticumSchedule(
                    id=SCHEDULE_A_ID,
                    class_id=CLASS_A_ID,
                    laboratory_id=LAB_A_ID,
                    teacher_user_id=TEACHER_A_ID,
                    subject="Chemistry",
                    weekday=1,
                    start_time=time(9),
                    end_time=time(10),
                    timezone_name="Asia/Jakarta",
                    effective_from=date(2026, 1, 1),
                    is_active=True,
                ),
                PracticumSchedule(
                    id=SCHEDULE_B_ID,
                    class_id=CLASS_B_ID,
                    laboratory_id=LAB_B_ID,
                    teacher_user_id=TEACHER_B_ID,
                    subject="Physics",
                    weekday=2,
                    start_time=time(10),
                    end_time=time(11),
                    timezone_name="Asia/Jakarta",
                    effective_from=date(2026, 1, 1),
                    is_active=True,
                ),
            ]
        )
        db.flush()
        a1_open = now - timedelta(days=25)
        a2_open = now - timedelta(days=20)
        a3_open = now - timedelta(days=15)
        for index, opened in enumerate((a1_open, a2_open, a3_open)):
            closed_session(
                db,
                UUID(f"00000000-0000-0000-0000-00000000010{index + 1}"),
                SCHEDULE_A_ID,
                opened,
            )
        a4_open = now - timedelta(days=10)
        closed_session(
            db, UUID("00000000-0000-0000-0000-000000000104"), SCHEDULE_A_ID, a4_open
        )
        db.add(
            AttendanceSession(
                id=UUID("00000000-0000-0000-0000-000000000105"),
                practicum_schedule_id=SCHEDULE_A_ID,
                opened_by_user_id=TEACHER_A_ID,
                status="active",
                opened_at=now - timedelta(days=2),
                grace_period_minutes=15,
            )
        )
        db.add(
            AttendanceSession(
                id=UUID("00000000-0000-0000-0000-000000000106"),
                practicum_schedule_id=SCHEDULE_A_ID,
                opened_by_user_id=TEACHER_A_ID,
                status="cancelled",
                opened_at=now - timedelta(days=12),
                grace_period_minutes=15,
            )
        )
        old_open = now - timedelta(days=40)
        closed_session(
            db, UUID("00000000-0000-0000-0000-000000000107"), SCHEDULE_A_ID, old_open
        )
        closed_session(
            db,
            UUID("00000000-0000-0000-0000-000000000108"),
            SCHEDULE_B_ID,
            now - timedelta(days=9),
        )
        db.flush()
        in_window = [
            UUID("00000000-0000-0000-0000-000000000101"),
            UUID("00000000-0000-0000-0000-000000000102"),
            UUID("00000000-0000-0000-0000-000000000103"),
            UUID("00000000-0000-0000-0000-000000000104"),
            UUID("00000000-0000-0000-0000-000000000105"),
        ]
        for session_id in in_window:
            roster(db, session_id, STUDENT_A1_ID, "S-A1", "Siswa A1")
            roster(db, session_id, STUDENT_A2_ID, "S-A2", "Siswa A2")
            roster(db, session_id, STUDENT_A3_ID, "S-A3", "Siswa A3")
        roster(
            db,
            UUID("00000000-0000-0000-0000-000000000106"),
            STUDENT_A1_ID,
            "S-A1",
            "Siswa A1",
        )
        roster(
            db,
            UUID("00000000-0000-0000-0000-000000000107"),
            STUDENT_A1_ID,
            "S-A1",
            "Siswa A1",
        )
        roster(
            db,
            UUID("00000000-0000-0000-0000-000000000108"),
            STUDENT_B1_ID,
            "S-B1",
            "Siswa B1",
        )
        db.flush()
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000101"),
            STUDENT_A1_ID,
            "absent",
            a1_open + timedelta(minutes=30),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000101"),
            STUDENT_A2_ID,
            "present",
            a1_open + timedelta(minutes=5),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000101"),
            STUDENT_A3_ID,
            "excused",
            a1_open + timedelta(minutes=5),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000102"),
            STUDENT_A1_ID,
            "absent",
            a2_open + timedelta(minutes=30),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000102"),
            STUDENT_A2_ID,
            "late",
            a2_open + timedelta(minutes=30),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000102"),
            STUDENT_A3_ID,
            "present",
            a2_open + timedelta(minutes=5),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000103"),
            STUDENT_A2_ID,
            "late",
            a3_open + timedelta(minutes=30),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000103"),
            STUDENT_A3_ID,
            "excused",
            a3_open + timedelta(minutes=5),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000104"),
            STUDENT_A1_ID,
            "present",
            a4_open + timedelta(minutes=5),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000104"),
            STUDENT_A2_ID,
            "late",
            a4_open + timedelta(minutes=30),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000104"),
            STUDENT_A3_ID,
            "present",
            a4_open + timedelta(minutes=5),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000107"),
            STUDENT_A1_ID,
            "absent",
            old_open + timedelta(minutes=30),
        )
        mark(
            db,
            UUID("00000000-0000-0000-0000-000000000108"),
            STUDENT_B1_ID,
            "absent",
            now - timedelta(days=9) + timedelta(minutes=30),
        )
    try:
        yield {
            "factory": factory,
            "a3_closed_at": a3_open + timedelta(hours=1),
        }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        if namespace_engine is not None:
            with namespace_engine.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
            namespace_engine.dispose()


def principal(role: RoleCode, user_id: UUID) -> AuthenticatedUser:
    return AuthenticatedUser(
        id=user_id,
        email=f"{role.value.lower()}@example.test",
        full_name=role.value,
        roles=frozenset({role}),
    )


def request(
    method: str,
    path: str,
    user: AuthenticatedUser | None = None,
    body: dict[str, object] | None = None,
) -> httpx.Response:
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    elif get_current_user in app.dependency_overrides:
        del app.dependency_overrides[get_current_user]

    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.request(method, path, json=body)

    return asyncio.run(send())


def rows_by_student(payload: dict[str, object]) -> dict[str, dict[str, object]]:
    items = payload["items"]
    assert isinstance(items, list)
    return {item["student_id"]: item for item in items}


def test_absent_rate_flags_student_with_counts(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", admin)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["effective_window_days"] == 30
    assert payload["effective_absence_pct_threshold"] == 20.0
    assert payload["effective_late_count_threshold"] == 3
    assert payload["policy_revision"] == 0
    row = rows_by_student(payload)[str(STUDENT_A1_ID)]
    assert row["total_sessions"] == 5
    assert row["absent_count"] == 3
    assert row["late_count"] == 0
    assert row["absence_pct"] == 60.0
    assert row["reasons"] == ["tingkat_absen"]
    assert row["class_name"] == "Class A"
    a3_closed_at = at_risk_database["a3_closed_at"]
    assert isinstance(a3_closed_at, datetime)
    last_absent_at = row["last_absent_at"]
    assert isinstance(last_absent_at, str)
    assert datetime.fromisoformat(last_absent_at) == a3_closed_at


def test_watchlist_generated_at_reuses_exact_query_cutoff(
    at_risk_database: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cutoff = datetime(2026, 11, 29, 16, 59, 59, tzinfo=UTC)
    start = cutoff - timedelta(days=30)
    monkeypatch.setattr(reports, "_at_risk_window", lambda *_: (start, cutoff))

    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", admin)

    assert response.status_code == 200
    assert datetime.fromisoformat(response.json()["generated_at"]) == cutoff


def test_repeated_lateness_flags_student(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", admin)
    assert response.status_code == 200, response.text
    row = rows_by_student(response.json())[str(STUDENT_A2_ID)]
    assert row["total_sessions"] == 5
    assert row["absent_count"] == 0
    assert row["late_count"] == 3
    assert row["absence_pct"] == 0.0
    assert row["reasons"] == ["sering_terlambat"]
    assert row["last_absent_at"] is None


def test_excused_records_never_count_as_absent(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request(
        "GET",
        "/api/v1/reports/attendance/at-risk?absence_pct=0&late_count=30",
        admin,
    )
    assert response.status_code == 200, response.text
    row = rows_by_student(response.json())[str(STUDENT_A3_ID)]
    assert row["total_sessions"] == 5
    assert row["absent_count"] == 0
    assert row["late_count"] == 0


def test_cancelled_sessions_excluded_from_totals(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", admin)
    assert response.status_code == 200, response.text
    row = rows_by_student(response.json())[str(STUDENT_A1_ID)]
    assert row["total_sessions"] == 5


def test_open_sessions_not_counted_as_absent(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", admin)
    assert response.status_code == 200, response.text
    row = rows_by_student(response.json())[str(STUDENT_A1_ID)]
    assert row["absent_count"] == 3


@pytest.mark.parametrize("status", ["active", "manual_override"])
def test_explicit_absence_flags_only_after_session_closes(
    at_risk_database: dict[str, object], status: str
) -> None:
    factory = at_risk_database["factory"]
    assert isinstance(factory, sessionmaker)
    session_id = UUID("00000000-0000-0000-0000-000000000105")
    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, session_id)
        assert attendance_session is not None
        attendance_session.status = status
        db.add(
            AttendanceRecord(
                session_id=session_id,
                student_id=STUDENT_A3_ID,
                status="absent",
                source="manual",
                recorded_at=attendance_session.opened_at + timedelta(minutes=30),
            )
        )
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    path = "/api/v1/reports/attendance/at-risk"
    while_open = request("GET", path, admin)
    assert while_open.status_code == 200, while_open.text
    assert str(STUDENT_A3_ID) not in rows_by_student(while_open.json())

    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, session_id)
        assert attendance_session is not None
        attendance_session.status = "closed"
        attendance_session.closed_at = attendance_session.opened_at + timedelta(hours=1)
    after_close = request("GET", path, admin)
    assert after_close.status_code == 200, after_close.text
    row = rows_by_student(after_close.json())[str(STUDENT_A3_ID)]
    assert row["total_sessions"] == 5
    assert row["absent_count"] == 1
    assert row["absence_pct"] == 20.0
    assert row["reasons"] == ["tingkat_absen"]


@pytest.mark.parametrize("explicit_absence", [False, True])
def test_watchlist_only_counts_sessions_closed_by_snapshot_cutoff(
    at_risk_database: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    explicit_absence: bool,
) -> None:
    factory = at_risk_database["factory"]
    assert isinstance(factory, sessionmaker)
    cutoff = datetime.now(UTC).replace(microsecond=0)
    final_at = cutoff + timedelta(seconds=1)
    session_id = UUID("00000000-0000-0000-0000-000000000105")
    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, session_id)
        assert attendance_session is not None
        attendance_session.status = "closed"
        attendance_session.closed_at = final_at
        if explicit_absence:
            db.add(
                AttendanceRecord(
                    session_id=session_id,
                    student_id=STUDENT_A3_ID,
                    status="absent",
                    source="manual",
                    recorded_at=attendance_session.opened_at + timedelta(minutes=10),
                )
            )
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    path = "/api/v1/reports/attendance/at-risk"
    start = cutoff - timedelta(days=30)
    monkeypatch.setattr(reports, "_at_risk_window", lambda *_: (start, cutoff))
    before_close = request("GET", path, admin)
    assert before_close.status_code == 200, before_close.text
    assert str(STUDENT_A3_ID) not in rows_by_student(before_close.json())

    monkeypatch.setattr(reports, "_at_risk_window", lambda *_: (start, final_at))
    at_close = request("GET", path, admin)
    assert at_close.status_code == 200, at_close.text
    row = rows_by_student(at_close.json())[str(STUDENT_A3_ID)]
    assert row["total_sessions"] == 5
    assert row["absent_count"] == 1
    assert row["absence_pct"] == 20.0


def test_sessions_outside_window_ignored(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request(
        "GET", "/api/v1/reports/attendance/at-risk?window_days=180", admin
    )
    assert response.status_code == 200, response.text
    row = rows_by_student(response.json())[str(STUDENT_A1_ID)]
    assert row["total_sessions"] == 6
    assert row["absent_count"] == 4


def test_teacher_sees_only_owned_schedules(
    at_risk_database: dict[str, object],
) -> None:
    teacher_a = principal(RoleCode.TEACHER, TEACHER_A_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", teacher_a)
    assert response.status_code == 200, response.text
    assert set(rows_by_student(response.json())) == {
        str(STUDENT_A1_ID),
        str(STUDENT_A2_ID),
    }
    teacher_b = principal(RoleCode.TEACHER, TEACHER_B_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", teacher_b)
    assert response.status_code == 200, response.text
    assert set(rows_by_student(response.json())) == {str(STUDENT_B1_ID)}


def test_admin_and_laborant_see_all_flagged_students(
    at_risk_database: dict[str, object],
) -> None:
    expected = {str(STUDENT_A1_ID), str(STUDENT_A2_ID), str(STUDENT_B1_ID)}
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", admin)
    assert response.status_code == 200, response.text
    assert set(rows_by_student(response.json())) == expected
    laborant = principal(RoleCode.LABORANT, LABORANT_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", laborant)
    # Default LABORANT scope has no REPORTS_READ; needs optional grant from admin.
    assert response.status_code == 403, response.text


def test_invalid_window_rejected_with_envelope(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    for query in ("window_days=0", "window_days=181"):
        response = request("GET", f"/api/v1/reports/attendance/at-risk?{query}", admin)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"


def test_missing_token_rejected(
    at_risk_database: dict[str, object],
) -> None:
    response = request("GET", "/api/v1/reports/attendance/at-risk", None)
    assert response.status_code == 401
    assert "error" in response.json()


def test_policy_returns_defaults_initially(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk/policy", admin)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "window_days": 30,
        "absence_pct_threshold": 20.0,
        "late_count_threshold": 3,
        "revision": 0,
        "updated_at": None,
    }


def test_policy_update_requires_manage_settings(
    at_risk_database: dict[str, object],
) -> None:
    teacher = principal(RoleCode.TEACHER, TEACHER_A_ID)
    response = request(
        "PUT",
        "/api/v1/reports/attendance/at-risk/policy",
        teacher,
        {"window_days": 60, "absence_pct_threshold": 50.0, "late_count_threshold": 5},
    )
    assert response.status_code == 403


def test_policy_update_publishes_revision(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    published = request(
        "PUT",
        "/api/v1/reports/attendance/at-risk/policy",
        admin,
        {"window_days": 60, "absence_pct_threshold": 50.0, "late_count_threshold": 5},
    )
    assert published.status_code == 200, published.text
    assert published.json()["revision"] == 1
    assert published.json()["absence_pct_threshold"] == 50.0

    stored = request("GET", "/api/v1/reports/attendance/at-risk/policy", admin)
    assert stored.status_code == 200
    assert stored.json()["window_days"] == 60
    assert stored.json()["revision"] == 1
    assert stored.json()["updated_at"] is not None


def test_policy_update_writes_audit_log(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    published = request(
        "PUT",
        "/api/v1/reports/attendance/at-risk/policy",
        admin,
        {"window_days": 60, "absence_pct_threshold": 50.0, "late_count_threshold": 5},
    )
    assert published.status_code == 200, published.text
    factory = at_risk_database["factory"]
    assert isinstance(factory, sessionmaker)
    with factory() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "runtime_configuration.published")
        )
        assert audit is not None
        assert audit.actor_user_id == ADMIN_ID
        assert audit.after_state is not None
        assert audit.after_state["scope_key"] == AT_RISK_POLICY_SCOPE
        assert audit.after_state["revision"] == 1


def test_policy_rejects_out_of_range_values(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request(
        "PUT",
        "/api/v1/reports/attendance/at-risk/policy",
        admin,
        {"window_days": 500, "absence_pct_threshold": 20.0, "late_count_threshold": 3},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_corrupt_stored_policy_falls_back_to_defaults(
    at_risk_database: dict[str, object],
) -> None:
    factory = at_risk_database["factory"]
    assert isinstance(factory, sessionmaker)
    with factory.begin() as session:
        session.add(
            RuntimeConfigurationVersion(
                scope_key=AT_RISK_POLICY_SCOPE,
                revision=1,
                settings={
                    "window_days": "segera",
                    "absence_pct_threshold": -5,
                    "late_count_threshold": 999,
                },
                actor_user_id=ADMIN_ID,
            )
        )
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk/policy", admin)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["window_days"] == 30
    assert payload["absence_pct_threshold"] == 20.0
    assert payload["late_count_threshold"] == 3
    assert payload["revision"] == 1


def test_query_thresholds_override_stored_policy(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    published = request(
        "PUT",
        "/api/v1/reports/attendance/at-risk/policy",
        admin,
        {"window_days": 30, "absence_pct_threshold": 90.0, "late_count_threshold": 30},
    )
    assert published.status_code == 200, published.text
    strict = request("GET", "/api/v1/reports/attendance/at-risk", admin)
    assert strict.status_code == 200
    assert str(STUDENT_A1_ID) not in rows_by_student(strict.json())
    relaxed = request("GET", "/api/v1/reports/attendance/at-risk?absence_pct=50", admin)
    assert relaxed.status_code == 200, relaxed.text
    payload = relaxed.json()
    assert payload["effective_absence_pct_threshold"] == 50.0
    assert payload["effective_late_count_threshold"] == 30
    assert payload["policy_revision"] == 1
    assert payload["items"][0]["student_id"] == str(STUDENT_B1_ID)
    assert rows_by_student(payload)[str(STUDENT_A1_ID)]["absence_pct"] == 60.0


def test_stored_window_days_drives_default_listing(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    published = request(
        "PUT",
        "/api/v1/reports/attendance/at-risk/policy",
        admin,
        {"window_days": 60, "absence_pct_threshold": 20.0, "late_count_threshold": 3},
    )
    assert published.status_code == 200, published.text
    default = request("GET", "/api/v1/reports/attendance/at-risk", admin)
    assert default.status_code == 200, default.text
    payload = default.json()
    assert payload["effective_window_days"] == 60
    assert payload["policy_revision"] == 1
    row = rows_by_student(payload)[str(STUDENT_A1_ID)]
    assert row["total_sessions"] == 6
    assert row["absent_count"] == 4
    narrowed = request(
        "GET", "/api/v1/reports/attendance/at-risk?window_days=30", admin
    )
    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json()["effective_window_days"] == 30
    assert rows_by_student(narrowed.json())[str(STUDENT_A1_ID)]["total_sessions"] == 5


def test_teacher_scope_survives_class_and_lab_filters(
    at_risk_database: dict[str, object],
) -> None:
    teacher_a = principal(RoleCode.TEACHER, TEACHER_A_ID)
    for query in (f"class_id={CLASS_B_ID}", f"laboratory_id={LAB_B_ID}"):
        response = request(
            "GET", f"/api/v1/reports/attendance/at-risk?{query}", teacher_a
        )
        assert response.status_code == 200, response.text
        assert response.json()["items"] == []
    own = request(
        "GET",
        f"/api/v1/reports/attendance/at-risk?class_id={CLASS_A_ID}",
        teacher_a,
    )
    assert own.status_code == 200, own.text
    assert set(rows_by_student(own.json())) == {
        str(STUDENT_A1_ID),
        str(STUDENT_A2_ID),
    }


def test_query_thresholds_capped_like_policy(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    for query in ("late_count=31", "absence_pct=101"):
        response = request("GET", f"/api/v1/reports/attendance/at-risk?{query}", admin)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"


def test_watchlist_name_and_number_follow_latest_eligible_roster_snapshot(
    at_risk_database: dict[str, object],
) -> None:
    factory = cast(sessionmaker[Session], at_risk_database["factory"])
    with factory.begin() as db:
        newest_a = db.get(
            AttendanceSession, UUID("00000000-0000-0000-0000-000000000105")
        )
        newest_b = db.get(
            AttendanceSession, UUID("00000000-0000-0000-0000-000000000108")
        )
        assert newest_a is not None and newest_b is not None
        latest_roster_a = db.scalars(
            select(SessionStudent).where(
                SessionStudent.session_id == newest_a.id,
                SessionStudent.student_id == STUDENT_A1_ID,
            )
        ).one()
        latest_roster_a.full_name_snapshot = "Nama Revisi A"
        latest_roster_a.student_number_snapshot = "A-REVISI"
        newest_b.opened_at = newest_a.opened_at + timedelta(days=1)
        newest_b.closed_at = newest_b.opened_at + timedelta(hours=1)
        db.add(
            SessionStudent(
                session_id=newest_b.id,
                student_id=STUDENT_A1_ID,
                full_name_snapshot="Nama Revisi B",
                student_number_snapshot="B-REVISI",
            )
        )
        closed_b = newest_b.closed_at.replace(tzinfo=UTC)

    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    path = "/api/v1/reports/attendance/at-risk"
    in_lab = request("GET", f"{path}?laboratory_id={LAB_A_ID}", admin)
    whole = request("GET", path, admin)
    assert in_lab.status_code == whole.status_code == 200
    a = rows_by_student(in_lab.json())[str(STUDENT_A1_ID)]
    b = rows_by_student(whole.json())[str(STUDENT_A1_ID)]
    assert (a["full_name"], a["student_number"], a["class_name"]) == (
        "Nama Revisi A",
        "A-REVISI",
        "Class A",
    )
    assert (b["full_name"], b["student_number"], b["class_name"]) == (
        "Nama Revisi B",
        "B-REVISI",
        "Class B",
    )
    assert (a["total_sessions"], a["absent_count"], a["late_count"]) == (5, 3, 0)
    assert (b["total_sessions"], b["absent_count"], b["late_count"]) == (6, 4, 0)
    assert (
        datetime.fromisoformat(str(a["last_absent_at"]))
        == at_risk_database["a3_closed_at"]
    )
    assert datetime.fromisoformat(str(b["last_absent_at"])) == closed_b


def test_watchlist_identical_rank_and_name_paginate_by_stable_student_id(
    at_risk_database: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    same_rank = {
        "full_name": "Nama Sama",
        "class_name": "Class A",
        "total_sessions": 1,
        "absent_count": 1,
        "late_count": 0,
        "last_absent_at": None,
    }
    # Model the database returning similarly ranked students in reverse order.
    monkeypatch.setattr(
        reports,
        "_aggregate_at_risk_rows",
        lambda *_args, **_kwargs: [
            {**same_rank, "student_id": STUDENT_A2_ID, "student_number": "S-A2"},
            {**same_rank, "student_id": STUDENT_A1_ID, "student_number": "S-A1"},
        ],
    )
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    path = "/api/v1/reports/attendance/at-risk?limit=1"
    for offset, student in enumerate((STUDENT_A1_ID, STUDENT_A2_ID)):
        response = request("GET", f"{path}&offset={offset}", admin)
        assert response.status_code == 200
        assert list(rows_by_student(response.json())) == [str(student)]
        assert response.json()["pagination"]["total"] == 2


def test_watchlist_sorted_by_absence_then_paginated(
    at_risk_database: dict[str, object],
) -> None:
    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request("GET", "/api/v1/reports/attendance/at-risk", admin)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert [item["student_id"] for item in payload["items"]] == [
        str(STUDENT_B1_ID),
        str(STUDENT_A1_ID),
        str(STUDENT_A2_ID),
    ]
    assert payload["pagination"]["total"] == 3
    first_page = request("GET", "/api/v1/reports/attendance/at-risk?limit=2", admin)
    assert first_page.status_code == 200, first_page.text
    assert [item["student_id"] for item in first_page.json()["items"]] == [
        str(STUDENT_B1_ID),
        str(STUDENT_A1_ID),
    ]
    assert first_page.json()["pagination"]["total"] == 3
    second_page = request(
        "GET", "/api/v1/reports/attendance/at-risk?limit=2&offset=2", admin
    )
    assert second_page.status_code == 200, second_page.text
    assert [item["student_id"] for item in second_page.json()["items"]] == [
        str(STUDENT_A2_ID)
    ]


def test_ews_follow_up_scoped_to_reader(
    at_risk_database: dict[str, object],
) -> None:
    from presensi_api.api.security.roles import Permission as _Permission
    from presensi_api.db.models import LaborantLabAssignment as _Assignment

    factory = at_risk_database["factory"]
    assert factory is not None
    with factory.begin() as db:  # type: ignore[attr-defined]
        from presensi_api.db.models import User as _User

        db.add(
            _User(
                id=LABORANT_ID,
                email="laborant@example.test",
                full_name="Laborant",
                password_hash="test-hash",
            )
        )
        db.flush()
        db.add(_Assignment(user_id=LABORANT_ID, laboratory_id=LAB_A_ID))

    teacher_a = principal(RoleCode.TEACHER, TEACHER_A_ID)
    # Guru A: siswa A1 dalam cakupan (roster jadwal miliknya) -> boleh.
    response = request(
        "POST",
        f"/api/v1/reports/attendance/at-risk/{STUDENT_A1_ID}/follow-ups",
        teacher_a,
        {"note": "Sudah hubungi orang tua."},
    )
    assert response.status_code in (200, 201), response.text
    # Guru A: siswa B1 di luar cakupan -> disamarkan sebagai tidak ada.
    response = request(
        "POST",
        f"/api/v1/reports/attendance/at-risk/{STUDENT_B1_ID}/follow-ups",
        teacher_a,
        {"note": "Seharusnya ditolak."},
    )
    assert response.status_code == 404, response.text
    response = request(
        "GET",
        f"/api/v1/reports/attendance/at-risk/{STUDENT_B1_ID}/follow-ups",
        teacher_a,
    )
    assert response.status_code == 404, response.text

    admin = principal(RoleCode.ADMIN, ADMIN_ID)
    response = request(
        "GET",
        f"/api/v1/reports/attendance/at-risk/{STUDENT_B1_ID}/follow-ups",
        admin,
    )
    assert response.status_code == 200, response.text

    laborant = AuthenticatedUser(
        id=LABORANT_ID,
        email="laborant@example.test",
        full_name="Laborant",
        roles=frozenset({RoleCode.LABORANT}),
        extra_permissions=frozenset({_Permission.EWS_READ, _Permission.EWS_FOLLOW_UP}),
    )
    # Laboran (lab A): siswa A1 boleh, siswa B1 (lab B) ditolak.
    response = request(
        "POST",
        f"/api/v1/reports/attendance/at-risk/{STUDENT_A1_ID}/follow-ups",
        laborant,
        {"note": "Catatan laboran lab A."},
    )
    assert response.status_code in (200, 201), response.text
    response = request(
        "POST",
        f"/api/v1/reports/attendance/at-risk/{STUDENT_B1_ID}/follow-ups",
        laborant,
        {"note": "Seharusnya ditolak lintas lab."},
    )
    assert response.status_code == 404, response.text
    # Status catatan hanya bisa diubah bila siswa dalam cakupan.
    created = request(
        "GET",
        f"/api/v1/reports/attendance/at-risk/{STUDENT_A1_ID}/follow-ups",
        laborant,
    )
    assert created.status_code == 200, created.text
    follow_up_id = created.json()[0]["id"]
    response = request(
        "PATCH",
        f"/api/v1/reports/attendance/at-risk/{STUDENT_A1_ID}/follow-ups/{follow_up_id}",
        laborant,
        {"status": "done"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "done"


@pytest.mark.parametrize("at_risk_database", ["sqlite", "postgresql"], indirect=True)
def test_ews_follow_up_status_retry_preserves_resolution_and_audit(
    at_risk_database: dict[str, object],
) -> None:
    teacher = principal(RoleCode.TEACHER, TEACHER_A_ID)
    base = f"/api/v1/reports/attendance/at-risk/{STUDENT_A1_ID}/follow-ups"
    created = request("POST", base, teacher, {"note": "Follow-up test."})
    assert created.status_code == 200, created.text
    follow_up_id = UUID(created.json()["id"])
    path = f"{base}/{follow_up_id}"
    factory = cast(sessionmaker[Session], at_risk_database["factory"])

    def resolution() -> datetime | None:
        with factory() as db:
            row = db.get(EwsFollowUp, follow_up_id)
            assert row is not None
            return row.resolved_at

    def set_status(value: str) -> None:
        response = request("PATCH", path, teacher, {"status": value})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == value

    set_status("done")
    first_resolution = resolution()
    assert first_resolution is not None
    set_status("done")
    assert resolution() == first_resolution
    set_status("open")
    set_status("open")
    assert resolution() is None
    set_status("done")
    second_resolution = resolution()
    assert second_resolution is not None and second_resolution > first_resolution
    with factory() as db:
        audit = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_id == follow_up_id,
                AuditLog.action == "ews.follow_up_updated",
            )
        ).all()
        assert len(audit) == 3
        assert [row.after_state for row in audit].count({"status": "done"}) == 2
        assert [row.after_state for row in audit].count({"status": "open"}) == 1
        assert [row.before_state for row in audit].count({"status": "open"}) == 2
        assert [row.before_state for row in audit].count({"status": "done"}) == 1


@pytest.mark.parametrize("at_risk_database", ["postgresql"], indirect=True)
def test_ews_double_submit_records_one_resolution_transition(
    at_risk_database: dict[str, object],
) -> None:
    teacher = principal(RoleCode.TEACHER, TEACHER_A_ID)
    base = f"/api/v1/reports/attendance/at-risk/{STUDENT_A1_ID}/follow-ups"
    created = request("POST", base, teacher, {"note": "Follow-up test."})
    assert created.status_code == 200, created.text
    follow_up_id = UUID(created.json()["id"])
    path = f"{base}/{follow_up_id}"
    factory = cast(sessionmaker[Session], at_risk_database["factory"])
    engine = cast(Engine, factory.kw["bind"])
    both_loaded = Barrier(2)

    def synchronize_reads(
        _connection: Connection,
        _cursor: DBAPICursor,
        statement: str,
        _parameters: object,
        _context: ExecutionContext | None,
        _executemany: bool,
    ) -> None:
        if "FROM ews_follow_ups" in statement and "FOR UPDATE" not in statement:
            both_loaded.wait(5)

    event.listen(engine, "after_cursor_execute", synchronize_reads)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = [
                pool.submit(request, "PATCH", path, teacher, {"status": "done"})
                for _ in range(2)
            ]
            results = [future.result(timeout=10) for future in (first, second)]
    finally:
        event.remove(engine, "after_cursor_execute", synchronize_reads)

    for response in results:
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "done"

    with factory() as db:
        row = db.get(EwsFollowUp, follow_up_id)
        assert row is not None and row.resolved_at is not None
        audit = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_id == follow_up_id,
                AuditLog.action == "ews.follow_up_updated",
            )
        ).all()
        assert len(audit) == 1


@pytest.mark.parametrize("at_risk_database", ["postgresql"], indirect=True)
@pytest.mark.parametrize(
    ("corrected_ordinal", "latest_ordinal", "expected_absence_count"),
    [(101, 103, 3), (104, 104, 4)],
    ids=["older-absence-note", "newly-corrected-latest-absence"],
)
def test_ews_last_absence_uses_session_finalization_not_correction_write_time(
    at_risk_database: dict[str, object],
    corrected_ordinal: int,
    latest_ordinal: int,
    expected_absence_count: int,
) -> None:
    factory = cast(sessionmaker[Session], at_risk_database["factory"])
    operator = AuthenticatedUser(
        id=TEACHER_A_ID,
        email="teacher-a@example.test",
        full_name="Teacher A",
        roles=frozenset({RoleCode.TEACHER}),
        extra_permissions=frozenset({Permission.ATTENDANCE_CORRECT_CLOSED}),
    )
    corrected_id = UUID(f"00000000-0000-0000-0000-{corrected_ordinal:012d}")
    latest_id = UUID(f"00000000-0000-0000-0000-{latest_ordinal:012d}")
    with factory() as db:
        finalized = db.get(AttendanceSession, latest_id)
        assert finalized is not None and finalized.closed_at is not None
        expected_latest = finalized.closed_at

    correction = request(
        "POST",
        f"/api/v1/attendance/sessions/{corrected_id}/manual-marks",
        operator,
        {
            "student_id": str(STUDENT_A1_ID),
            "status": "absent",
            "note": "Riwayat sesi diverifikasi dari daftar presensi.",
        },
    )
    assert correction.status_code == 201, correction.text
    written_at = datetime.fromisoformat(correction.json()["record"]["recorded_at"])
    assert written_at > expected_latest
    watchlist = request("GET", "/api/v1/reports/attendance/at-risk", operator)
    assert watchlist.status_code == 200, watchlist.text
    item = rows_by_student(watchlist.json())[str(STUDENT_A1_ID)]
    assert item["absent_count"] == expected_absence_count
    assert datetime.fromisoformat(cast(str, item["last_absent_at"])) == expected_latest
