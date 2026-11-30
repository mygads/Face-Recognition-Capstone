from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.roles import (
    AuthenticatedUser,
    Permission,
    RoleCode,
    principal_for_user,
)
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AttendanceRecord,
    AttendanceSession,
    AuditLog,
    ClassStudent,
    Device,
    LaborantLabAssignment,
    Laboratory,
    PracticumSchedule,
    RecognitionEvent,
    Role,
    SchoolClass,
    SessionStudent,
    Student,
    User,
    UserRole,
)
from presensi_api.db.seed_roles import seed_roles
from presensi_api.db.session import get_db_session
from presensi_api.main import app

TEACHER_ID = UUID(int=901)
OTHER_TEACHER_ID = UUID(int=902)


@pytest.fixture
def manual_marks_database() -> Generator[
    tuple[sessionmaker[Session], dict[str, UUID]], None, None
]:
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
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=TEACHER_ID,
        email="teacher@example.test",
        full_name="Synthetic Teacher",
        roles=frozenset({RoleCode.TEACHER}),
    )

    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    with factory.begin() as db:
        seed_roles(db)
        teacher = User(
            id=TEACHER_ID,
            email="teacher@example.test",
            full_name="Synthetic Teacher",
            password_hash="unused-test-hash",
        )
        other_teacher = User(
            id=OTHER_TEACHER_ID,
            email="other@example.test",
            full_name="Other Teacher",
            password_hash="unused-test-hash",
        )
        school_class = SchoolClass(
            code="X-M",
            name="Synthetic Class",
            grade=10,
            academic_year="2026-2027",
        )
        laboratory = Laboratory(code="LAB-M", name="Lab M")
        first = Student(student_number="S-001", full_name="Siswa Satu")
        second = Student(student_number="S-002", full_name="Siswa Dua")
        outsider = Student(student_number="S-003", full_name="Outside Roster")
        db.add_all(
            [teacher, other_teacher, school_class, laboratory, first, second, outsider]
        )
        db.flush()
        teacher_role = db.scalar(
            select(Role).where(Role.code == RoleCode.TEACHER.value)
        )
        assert teacher_role is not None
        db.add_all(
            [
                UserRole(user_id=teacher.id, role_id=teacher_role.id),
                UserRole(user_id=other_teacher.id, role_id=teacher_role.id),
            ]
        )
        schedule = PracticumSchedule(
            class_id=school_class.id,
            laboratory_id=laboratory.id,
            teacher_user_id=teacher.id,
            subject="Synthetic Practicum",
            weekday=local_now.weekday(),
            start_time=time(0, 0),
            end_time=time(23, 59),
            timezone_name="Asia/Jakarta",
            effective_from=local_now.date(),
            effective_through=local_now.date(),
        )
        other_schedule = PracticumSchedule(
            class_id=school_class.id,
            laboratory_id=laboratory.id,
            teacher_user_id=other_teacher.id,
            subject="Other Practicum",
            weekday=local_now.weekday(),
            start_time=time(0, 0),
            end_time=time(23, 59),
            timezone_name="Asia/Jakarta",
            effective_from=local_now.date(),
            effective_through=local_now.date(),
        )
        db.add_all([schedule, other_schedule])
        db.flush()
        db.add_all(
            [
                ClassStudent(class_id=school_class.id, student_id=first.id),
                ClassStudent(class_id=school_class.id, student_id=second.id),
            ]
        )
        opened_at = datetime.now(UTC)
        own_session = AttendanceSession(
            practicum_schedule_id=schedule.id,
            opened_by_user_id=teacher.id,
            status="manual_override",
            opened_at=opened_at,
            grace_period_minutes=15,
        )
        other_session = AttendanceSession(
            practicum_schedule_id=other_schedule.id,
            opened_by_user_id=other_teacher.id,
            status="active",
            opened_at=opened_at,
            grace_period_minutes=15,
        )
        db.add_all([own_session, other_session])
        db.flush()
        for attendance_session in (own_session, other_session):
            for student in (first, second):
                db.add(
                    SessionStudent(
                        session_id=attendance_session.id,
                        student_id=student.id,
                        student_number_snapshot=student.student_number,
                        full_name_snapshot=student.full_name,
                        snapshot_taken_at=opened_at,
                    )
                )
        ids = {
            "teacher": teacher.id,
            "schedule": schedule.id,
            "session": own_session.id,
            "other_session": other_session.id,
            "first": first.id,
            "second": second.id,
            "outsider": outsider.id,
        }
    yield factory, ids
    app.dependency_overrides.clear()
    engine.dispose()


def post_mark(session_id: UUID, body: dict[str, object] | None) -> httpx.Response:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.post(
                f"/api/v1/attendance/sessions/{session_id}/manual-marks",
                json=body,
            )

    return asyncio.run(send())


@pytest.mark.parametrize("attendance_status", ["present", "late", "absent", "excused"])
def test_manual_mark_records_each_status_without_overwrite(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
    attendance_status: str,
) -> None:
    factory, ids = manual_marks_database
    response = post_mark(
        ids["session"],
        {"student_id": str(ids["first"]), "status": attendance_status},
    )
    assert response.status_code == 201, response.text
    record = response.json()["record"]
    assert record["session_id"] == str(ids["session"])
    assert record["student_id"] == str(ids["first"])
    assert record["status"] == attendance_status
    assert record["source"] == "manual"
    assert record["recognition_event_id"] is None

    with factory() as db:
        stored = db.scalar(select(AttendanceRecord))
        assert stored is not None
        assert stored.recorded_by_user_id == TEACHER_ID
        assert stored.source == "manual"
        audit = db.scalar(
            select(AuditLog).where(AuditLog.action == "attendance.manual_marked")
        )
        assert audit is not None
        assert audit.actor_user_id == TEACHER_ID
        assert audit.after_state is not None
        assert audit.after_state["status"] == attendance_status
        assert audit.after_state["source"] == "manual"


def test_manual_mark_note_is_trimmed_and_blank_becomes_none(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = manual_marks_database
    response = post_mark(
        ids["session"],
        {
            "student_id": str(ids["first"]),
            "status": "excused",
            "note": "  Surat dokter  ",
        },
    )
    assert response.status_code == 201, response.text
    blank = post_mark(
        ids["session"],
        {"student_id": str(ids["second"]), "status": "absent", "note": "   "},
    )
    assert blank.status_code == 201, blank.text

    with factory() as db:
        audits = db.scalars(
            select(AuditLog)
            .where(AuditLog.action == "attendance.manual_marked")
            .order_by(AuditLog.created_at)
        ).all()
        notes = []
        for audit in audits:
            assert audit.after_state is not None
            notes.append(audit.after_state["note"])
        assert notes == [
            "Surat dokter",
            None,
        ]


def test_manual_mark_rejects_long_note(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = manual_marks_database
    response = post_mark(
        ids["session"],
        {"student_id": str(ids["first"]), "status": "present", "note": "x" * 501},
    )
    assert response.status_code == 422


def test_manual_mark_is_teacher_scoped(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = manual_marks_database
    response = post_mark(
        ids["other_session"],
        {"student_id": str(ids["first"]), "status": "present"},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "session_not_found"

    roster = asyncio.run(_get(f"/api/v1/sessions/{ids['other_session']}/roster"))
    assert roster.status_code == 404


async def _get(path: str) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        return await client.get(path)


def test_manual_mark_unknown_and_outside_roster_students(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = manual_marks_database
    unknown = post_mark(
        ids["session"], {"student_id": str(uuid4()), "status": "present"}
    )
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "student_not_found"

    outside = post_mark(
        ids["session"], {"student_id": str(ids["outsider"]), "status": "present"}
    )
    assert outside.status_code == 404
    assert outside.json()["error"]["code"] == "student_not_in_session_roster"


def test_manual_mark_updates_existing_record_directly_without_correction_flow(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    """Pengganti alur koreksi: tandai manual langsung memperbarui catatan."""
    factory, ids = manual_marks_database
    first = post_mark(
        ids["session"], {"student_id": str(ids["first"]), "status": "present"}
    )
    assert first.status_code == 201
    duplicate = post_mark(
        ids["session"],
        {"student_id": str(ids["first"]), "status": "late", "note": "ralat langsung"},
    )
    assert duplicate.status_code == 201, duplicate.text
    assert duplicate.json()["record"]["status"] == "late"

    with factory.begin() as db:
        laboratory = db.scalars(select(Laboratory)).one()
        device = Device(
            laboratory_id=laboratory.id,
            name="Synthetic Edge",
            device_type="edge_pc",
        )
        db.add(device)
        db.flush()
        event = RecognitionEvent(
            event_uuid=uuid4(),
            session_id=ids["session"],
            device_id=device.id,
            recognized_student_id=ids["second"],
            occurred_at=datetime.now(UTC),
            outcome="matched",
            model_name="synthetic",
            model_version="v1",
        )
        db.add(event)
        db.flush()
        db.add(
            AttendanceRecord(
                session_id=ids["session"],
                student_id=ids["second"],
                recognition_event_id=event.id,
                recorded_by_user_id=None,
                status="present",
                source="face_recognition",
                recorded_at=datetime.now(UTC),
            )
        )
    over_recognition = post_mark(
        ids["session"],
        {
            "student_id": str(ids["second"]),
            "status": "late",
            "note": "ralat langsung oleh guru",
        },
    )
    assert over_recognition.status_code == 201, over_recognition.text
    assert over_recognition.json()["record"]["status"] == "late"
    assert over_recognition.json()["record"]["source"] == "manual"
    assert over_recognition.json()["record"]["recognition_event_id"] is None


def _close_session(
    factory: sessionmaker[Session], session_id: UUID, status: str = "closed"
) -> None:
    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, session_id)
        assert attendance_session is not None
        attendance_session.status = status


def _lab_id(factory: sessionmaker[Session]) -> UUID:
    with factory() as db:
        return db.query(Laboratory).one().id


def _teacher_with_correction_grant() -> AuthenticatedUser:
    return AuthenticatedUser(
        id=TEACHER_ID,
        email="teacher@example.test",
        full_name="Synthetic Teacher",
        roles=frozenset({RoleCode.TEACHER}),
        extra_permissions=frozenset({Permission.ATTENDANCE_CORRECT_CLOSED}),
    )


@pytest.mark.parametrize("replace_arrival", [False, True])
def test_closed_session_correction_with_grant_updates_ai_record(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
    replace_arrival: bool,
) -> None:
    """Koreksi pascasesi berizin: catatan AI diperbarui, provenance manual."""
    factory, ids = manual_marks_database
    lab_id = _lab_id(factory)
    event_id, original = _seed_ai_record(factory, ids["session"], ids["first"], lab_id)
    adjusted = original - timedelta(seconds=1)
    _close_session(factory, ids["session"])
    app.dependency_overrides[get_current_user] = _teacher_with_correction_grant
    try:
        payload: dict[str, object] = {
            "student_id": str(ids["first"]),
            "status": "late",
            "note": "ralat pascasesi oleh guru",
        }
        if replace_arrival:
            payload["occurred_at"] = adjusted.isoformat()
        corrected = post_mark(ids["session"], payload)
    finally:
        del app.dependency_overrides[get_current_user]
    assert corrected.status_code == 201, corrected.text
    record = corrected.json()["record"]
    assert record["status"] == "late"
    assert record["source"] == "manual"
    assert record["recognition_event_id"] is None
    with factory() as db:
        audit = db.scalar(
            select(AuditLog).where(AuditLog.action == "attendance.manual_updated")
        )
        assert audit is not None
        assert audit.actor_user_id == TEACHER_ID
        assert audit.before_state is not None
        assert audit.before_state["session_status"] == "closed"
        assert audit.before_state["source"] == "face_recognition"
        assert audit.before_state["occurred_at"] == original.isoformat()
        assert audit.after_state is not None
        expected = adjusted if replace_arrival else original
        assert audit.after_state["occurred_at"] == expected.isoformat()
        assert datetime.fromisoformat(record["occurred_at"]) == expected
        ai_event = db.get(RecognitionEvent, event_id)
        assert ai_event is not None
        assert ai_event.occurred_at.replace(tzinfo=UTC) == original


@pytest.mark.parametrize("known_arrival", [False, True])
def test_closed_session_new_mark_requires_reason(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
    known_arrival: bool,
) -> None:
    """Catatan baru pada sesi tertutup wajib beralasan (422), lalu 201."""
    factory, ids = manual_marks_database
    _close_session(factory, ids["session"])
    app.dependency_overrides[get_current_user] = _teacher_with_correction_grant
    with factory() as db:
        session = db.get(AttendanceSession, ids["session"])
        assert session is not None
        arrival = session.opened_at.replace(tzinfo=UTC)
    try:
        without_reason = post_mark(
            ids["session"],
            {"student_id": str(ids["second"]), "status": "present"},
        )
        assert without_reason.status_code == 422
        assert without_reason.json()["error"]["code"] == "reason_required"
        payload: dict[str, object] = {
            "student_id": str(ids["second"]),
            "status": "present",
            "note": "siswa menyusul setelah sesi ditutup",
        }
        if known_arrival:
            payload["occurred_at"] = arrival.isoformat()
        with_reason = post_mark(ids["session"], payload)
    finally:
        del app.dependency_overrides[get_current_user]
    assert with_reason.status_code == 201, with_reason.text
    assert with_reason.json()["record"]["source"] == "manual"
    with factory() as db:
        audit = db.scalars(
            select(AuditLog).where(AuditLog.action == "attendance.manual_marked")
        ).one()
        assert audit.after_state is not None
        assert audit.after_state["occurred_at"] == (
            arrival.isoformat() if known_arrival else None
        )


def test_teacher_closed_session_correction_uses_default_session_view_permission(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    """Grant koreksi memakai default guru lalu membuka alur koreksi API."""
    factory, ids = manual_marks_database
    from presensi_api.api.security.roles import TEACHER_GRANTABLE_PERMISSIONS

    assert Permission.ATTENDANCE_CORRECT_CLOSED in TEACHER_GRANTABLE_PERMISSIONS
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=TEACHER_ID,
        email="admin-grant@example.test",
        full_name="Grant Admin",
        roles=frozenset({RoleCode.ADMIN}),
    )
    try:
        grants_url = f"/api/v1/accounts/{TEACHER_ID}/permission-grants"
        import asyncio as _asyncio

        async def grant(permission: str) -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                return await client.post(grants_url, json={"permission": permission})

        async def list_grants() -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                return await client.get(grants_url)

        before_grant = _asyncio.run(list_grants())
        assert before_grant.status_code == 200, before_grant.text
        before_state = before_grant.json()
        assert "session_view" in before_state["base_permissions"]
        assert "attendance_read" in before_state["base_permissions"]
        assert before_state["extra_permissions"] == []
        assert before_state["grantable"] == ["attendance_correct_closed"]
        denied = _asyncio.run(grant("device_operate"))
        assert denied.status_code == 403, denied.text
        assert denied.json()["error"]["code"] == "grant_forbidden"

        granted = _asyncio.run(grant("attendance_correct_closed"))
        assert granted.status_code == 201, granted.text

        grant_state = _asyncio.run(list_grants())
        assert grant_state.status_code == 200, grant_state.text
        assert "session_view" in grant_state.json()["base_permissions"]
        assert grant_state.json()["grantable"] == ["attendance_correct_closed"]
        assert "attendance_correct_closed" in grant_state.json()["extra_permissions"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    def persisted_teacher_principal() -> AuthenticatedUser:
        with factory() as db:
            teacher = db.get(User, TEACHER_ID)
            assert teacher is not None
            return principal_for_user(db, teacher)

    lab_id = _lab_id(factory)
    _seed_ai_record(factory, ids["session"], ids["first"], lab_id)
    _close_session(factory, ids["session"])
    app.dependency_overrides[get_current_user] = persisted_teacher_principal
    try:
        teacher = persisted_teacher_principal()
        assert Permission.SESSION_VIEW in teacher.permissions
        assert Permission.ATTENDANCE_CORRECT_CLOSED in teacher.permissions
        corrected = post_mark(
            ids["session"],
            {
                "student_id": str(ids["first"]),
                "status": "late",
                "note": "koreksi pascasesi dari grant tersimpan",
            },
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert corrected.status_code == 201, corrected.text
    assert corrected.json()["record"]["status"] == "late"
    assert corrected.json()["record"]["source"] == "manual"


def test_closed_session_laborant_with_grant_and_lab_scope_succeeds(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    """Laboran ber-grant + satu lab cakupan bisa mengoreksi sesi tertutup."""
    factory, ids = manual_marks_database
    laboran_id = uuid4()
    with factory.begin() as db:
        laboratory = db.scalars(select(Laboratory)).one()
        db.add(
            User(
                id=laboran_id,
                email="laboran-closed@example.test",
                full_name="Laboran Closed",
                password_hash="unused-test-hash",
            )
        )
        db.flush()
        db.add(LaborantLabAssignment(user_id=laboran_id, laboratory_id=laboratory.id))
    lab_id = _lab_id(factory)
    _seed_ai_record(factory, ids["session"], ids["first"], lab_id)
    _close_session(factory, ids["session"])
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=laboran_id,
        email="laboran-closed@example.test",
        full_name="Laboran Closed",
        roles=frozenset({RoleCode.LABORANT}),
        extra_permissions=frozenset(
            {
                Permission.SESSION_VIEW,
                Permission.ATTENDANCE_MANUAL,
                Permission.ATTENDANCE_CORRECT_CLOSED,
            }
        ),
    )
    try:
        corrected = post_mark(
            ids["session"],
            {
                "student_id": str(ids["first"]),
                "status": "absent",
                "note": "koreksi laboran pascasesi",
            },
        )
    finally:
        del app.dependency_overrides[get_current_user]
    assert corrected.status_code == 201, corrected.text
    assert corrected.json()["record"]["source"] == "manual"


def test_manual_mark_on_inactive_session_conflicts(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = manual_marks_database
    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, ids["session"])
        assert attendance_session is not None
        attendance_session.status = "closed"
    closed = post_mark(
        ids["session"], {"student_id": str(ids["first"]), "status": "present"}
    )
    assert closed.status_code == 409
    assert closed.json()["error"]["code"] == "session_inactive"

    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, ids["session"])
        assert attendance_session is not None
        attendance_session.status = "cancelled"
    cancelled = post_mark(
        ids["session"], {"student_id": str(ids["first"]), "status": "present"}
    )
    assert cancelled.status_code == 409
    assert cancelled.json()["error"]["code"] == "session_inactive"


def test_manual_mark_requires_session_operator_permission(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = manual_marks_database
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=uuid4(),
        email="nobody@example.test",
        full_name="No Roles",
        roles=frozenset(),
    )
    try:
        forbidden = post_mark(
            ids["session"], {"student_id": str(ids["first"]), "status": "present"}
        )
    finally:
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            id=TEACHER_ID,
            email="teacher@example.test",
            full_name="Synthetic Teacher",
            roles=frozenset({RoleCode.TEACHER}),
        )
    assert forbidden.status_code == 403


def test_manual_mark_rejects_unknown_session(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = manual_marks_database
    response = post_mark(
        uuid4(), {"student_id": str(ids["first"]), "status": "present"}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "session_not_found"


def test_session_roster_reports_record_status(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = manual_marks_database
    before = asyncio.run(_get(f"/api/v1/sessions/{ids['session']}/roster"))
    assert before.status_code == 200
    assert {row["student_id"]: row["record_status"] for row in before.json()} == {
        str(ids["first"]): None,
        str(ids["second"]): None,
    }

    marked = post_mark(
        ids["session"], {"student_id": str(ids["first"]), "status": "late"}
    )
    assert marked.status_code == 201

    after = asyncio.run(_get(f"/api/v1/sessions/{ids['session']}/roster"))
    assert after.status_code == 200
    assert {row["student_id"]: row["record_status"] for row in after.json()} == {
        str(ids["first"]): "late",
        str(ids["second"]): None,
    }


def test_manual_mark_never_accepts_image_or_embedding_fields(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = manual_marks_database
    response = post_mark(
        ids["session"],
        {
            "student_id": str(ids["first"]),
            "status": "present",
            "image_base64": "aGVsbG8=",
            "embedding": [0.1, 0.2],
        },
    )
    assert response.status_code == 422


def test_manual_mark_note_surfaces_in_response_roster_and_list(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    """Teacher note must be readable, not only buried in audit JSON (R26)."""
    factory, ids = manual_marks_database
    response = post_mark(
        ids["session"],
        {
            "student_id": str(ids["first"]),
            "status": "excused",
            "note": "Surat dokter dari TU",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["record"]["note"] == "Surat dokter dari TU"

    plain = post_mark(
        ids["session"],
        {"student_id": str(ids["second"]), "status": "present"},
    )
    assert plain.status_code == 201, plain.text
    assert plain.json()["record"]["note"] is None

    roster = asyncio.run(_get(f"/api/v1/sessions/{ids['session']}/roster"))
    assert roster.status_code == 200
    by_student = {row["student_id"]: row for row in roster.json()}
    assert by_student[str(ids["first"])]["record_note"] == "Surat dokter dari TU"
    assert by_student[str(ids["second"])]["record_note"] is None

    listed = asyncio.run(_get(f"/api/v1/attendance?session_id={ids['session']}"))
    assert listed.status_code == 200, listed.text
    by_student_list = {row["student_id"]: row for row in listed.json()["items"]}
    assert by_student_list[str(ids["first"])]["note"] == "Surat dokter dari TU"
    assert by_student_list[str(ids["second"])]["note"] is None

    with factory() as db:
        stored = db.scalars(select(AttendanceRecord)).all()
        assert {str(row.student_id): row.note for row in stored} == {
            str(ids["first"]): "Surat dokter dari TU",
            str(ids["second"]): None,
        }


def _seed_ai_record(
    factory: sessionmaker[Session],
    session_id: UUID,
    student_id: UUID,
    lab_id: UUID,
) -> tuple[UUID, datetime]:
    """Sisipkan record face_recognition + event seperti hasil edge."""
    occurred = datetime.now(UTC).replace(microsecond=0)
    with factory.begin() as db:
        device = Device(
            laboratory_id=lab_id,
            name="edge-ai-01",
            device_type="edge_pc",
            deployment_profile="AI_EDGE",
        )
        db.add(device)
        db.flush()
        event_row = RecognitionEvent(
            event_uuid=uuid4(),
            session_id=session_id,
            device_id=device.id,
            recognized_student_id=student_id,
            occurred_at=occurred,
            outcome="matched",
            model_name="SFace",
            model_version="2021dec",
        )
        db.add(event_row)
        db.flush()
        db.add(
            AttendanceRecord(
                session_id=session_id,
                student_id=student_id,
                recognition_event_id=event_row.id,
                status="present",
                source="face_recognition",
                recorded_at=occurred,
                occurred_at=occurred,
            )
        )
    return event_row.id, occurred


def test_direct_update_ai_record_flips_source_keeps_event_and_occurred_at(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    """Regresi P0 provenance: edit record AI -> source manual, event tetap
    tertaut (replay idempoten), occurred_at tidak terhapus bila tak dikirim."""
    factory, ids = manual_marks_database
    with factory() as db:
        lab = db.query(Laboratory).one()
        lab_id = lab.id
    event_id, occurred = _seed_ai_record(factory, ids["session"], ids["first"], lab_id)
    response = post_mark(
        ids["session"],
        {
            "student_id": str(ids["first"]),
            "status": "late",
            "note": "Siswa datang setelah bel, koreksi guru.",
        },
    )
    assert response.status_code == 201, response.text
    record = response.json()["record"]
    assert record["source"] == "manual"
    assert record["recognition_event_id"] is None
    assert record["status"] == "late"
    assert record["occurred_at"] is not None
    with factory() as db:
        row = db.scalar(
            select(AttendanceRecord).where(
                AttendanceRecord.session_id == ids["session"],
                AttendanceRecord.student_id == ids["first"],
            )
        )
        assert row is not None
        assert row.source == "manual"
        assert row.recognition_event_id is None
        assert row.occurred_at is not None
        assert row.occurred_at.replace(tzinfo=UTC) == occurred
        audit = db.scalar(
            select(AuditLog).where(AuditLog.action == "attendance.manual_updated")
        )
        assert audit is not None
        assert audit.before_state is not None
        assert audit.after_state is not None
        assert audit.before_state["source"] == "face_recognition"
        assert audit.before_state["status"] == "present"
        assert audit.before_state["recognition_event_id"] == str(event_id)
        assert audit.after_state["source"] == "manual"
        assert audit.after_state["status"] == "late"
        assert audit.after_state["recognition_event_id"] is None


def test_direct_update_requires_reason(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    """Update tanpa alasan -> 422; catatan tidak berubah."""
    factory, ids = manual_marks_database
    created = post_mark(
        ids["session"],
        {"student_id": str(ids["second"]), "status": "present"},
    )
    assert created.status_code == 201, created.text
    denied = post_mark(
        ids["session"],
        {"student_id": str(ids["second"]), "status": "late"},
    )
    assert denied.status_code == 422
    assert denied.json()["error"]["code"] == "reason_required"
    denied_blank = post_mark(
        ids["session"],
        {"student_id": str(ids["second"]), "status": "late", "note": "   "},
    )
    assert denied_blank.status_code == 422
    with factory() as db:
        row = db.scalar(
            select(AttendanceRecord).where(
                AttendanceRecord.session_id == ids["session"],
                AttendanceRecord.student_id == ids["second"],
            )
        )
        assert row is not None
        assert row.status == "present"
        assert row.source == "manual"


def test_closed_session_correction_grant_alone_suffices_without_manual_permission(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    """Regresi P1: laboran koreksi-saja (tanpa ATTENDANCE_MANUAL) boleh
    mengoreksi sesi closed — sebelumnya ditolak 403 di guard router."""
    factory, ids = manual_marks_database
    laboran_id = uuid4()
    with factory.begin() as db:
        laboratory = db.scalars(select(Laboratory)).one()
        db.add(
            User(
                id=laboran_id,
                email="laboran-correct-only@example.test",
                full_name="Laboran Correct Only",
                password_hash="unused-test-hash",
            )
        )
        db.flush()
        db.add(LaborantLabAssignment(user_id=laboran_id, laboratory_id=laboratory.id))
    lab_id = _lab_id(factory)
    _seed_ai_record(factory, ids["session"], ids["first"], lab_id)
    _close_session(factory, ids["session"])
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=laboran_id,
        email="laboran-correct-only@example.test",
        full_name="Laboran Correct Only",
        roles=frozenset({RoleCode.LABORANT}),
        extra_permissions=frozenset(
            {
                Permission.SESSION_VIEW,
                Permission.ATTENDANCE_CORRECT_CLOSED,
            }
        ),
    )
    try:
        corrected = post_mark(
            ids["session"],
            {
                "student_id": str(ids["first"]),
                "status": "absent",
                "note": "koreksi pascasesi tanpa izin manual",
            },
        )
    finally:
        del app.dependency_overrides[get_current_user]
    assert corrected.status_code == 201, corrected.text
    assert corrected.json()["record"]["source"] == "manual"


def test_cancelled_session_rejects_correction_even_with_grant(
    manual_marks_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    """Regresi P1: sesi cancelled tidak dapat dikoreksi siapa pun —
    pemegang izin koreksi pun tetap 409 session_inactive."""
    factory, ids = manual_marks_database
    lab_id = _lab_id(factory)
    _seed_ai_record(factory, ids["session"], ids["first"], lab_id)
    _close_session(factory, ids["session"], status="cancelled")
    app.dependency_overrides[get_current_user] = _teacher_with_correction_grant
    try:
        teacher_attempt = post_mark(
            ids["session"],
            {
                "student_id": str(ids["first"]),
                "status": "present",
                "note": "upaya koreksi sesi batal",
            },
        )
    finally:
        del app.dependency_overrides[get_current_user]
    assert teacher_attempt.status_code == 409, teacher_attempt.text
    assert teacher_attempt.json()["error"]["code"] == "session_inactive"
