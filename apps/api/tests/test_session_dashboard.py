from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta
from typing import cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import WebSocket
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema
from starlette.websockets import WebSocketDisconnect

from presensi_api.api.security.config import AuthSettings
from presensi_api.api.security.dependencies import get_current_user, issue_access_token
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.api.v1.routers.session_dashboard import stream_session_updates
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AttendanceRecord,
    AttendanceSession,
    Device,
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
from presensi_api.db.session import get_db_session
from presensi_api.main import app


@pytest.fixture
def dashboard_database(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Generator[tuple[sessionmaker[Session], dict[str, UUID]], None, None]:
    monkeypatch.setenv("JWT_SECRET", "session-dashboard-test-secret-000000")
    monkeypatch.setenv("SESSION_DASHBOARD_POLL_SECONDS", "0.25")
    monkeypatch.setenv("PRESENSI_RETENTION_SWEEP_HOURS", "0")
    monkeypatch.setattr("presensi_api.main._run_session_auto_close_sweep", lambda: None)
    namespace_engine = None
    schema = f"staged_dashboard_{uuid4().hex}"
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

    admin = AuthenticatedUser(
        id=UUID(int=9401),
        email="admin@example.test",
        full_name="Synthetic Admin",
        roles=frozenset({RoleCode.ADMIN}),
    )
    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_current_user] = lambda: admin

    local_now = datetime.now(ZoneInfo("Asia/Jakarta"))
    with factory.begin() as db:
        user = User(
            id=admin.id,
            email=admin.email,
            full_name=admin.full_name,
            password_hash="unused-test-hash",
        )
        role = Role(code="ADMIN", name="Administrator")
        school_class = SchoolClass(
            code="X-TEST",
            name="Kelas Uji",
            grade=10,
            academic_year="2026-2027",
        )
        laboratory = Laboratory(code="LAB-TEST", name="Lab Uji")
        students = [
            Student(student_number=f"S-{index:03}", full_name=f"Siswa {index}")
            for index in range(1, 4)
        ]
        db.add_all([user, role, school_class, laboratory, *students])
        db.flush()
        db.add(UserRole(user_id=user.id, role_id=role.id))
        schedule = PracticumSchedule(
            class_id=school_class.id,
            laboratory_id=laboratory.id,
            teacher_user_id=user.id,
            subject="Praktikum Uji",
            weekday=local_now.weekday(),
            start_time=time(0, 0),
            end_time=time(23, 59, 59),
            timezone_name="Asia/Jakarta",
            effective_from=local_now.date(),
            effective_through=local_now.date(),
        )
        device = Device(
            laboratory_id=laboratory.id,
            name="Kamera Lab Uji",
            device_type="edge_pc",
            last_seen_at=datetime.now(UTC),
        )
        db.add_all([schedule, device])
        db.flush()
        attendance_session = AttendanceSession(
            practicum_schedule_id=schedule.id,
            opened_by_user_id=user.id,
            status="active",
            opened_at=datetime.now(UTC),
            grace_period_minutes=15,
        )
        db.add(attendance_session)
        db.flush()
        db.add_all(
            [
                SessionStudent(
                    session_id=attendance_session.id,
                    student_id=student.id,
                    student_number_snapshot=student.student_number,
                    full_name_snapshot=student.full_name,
                )
                for student in students
            ]
        )
        recognition = RecognitionEvent(
            event_uuid=UUID(int=9402),
            session_id=attendance_session.id,
            device_id=device.id,
            recognized_student_id=students[0].id,
            occurred_at=datetime.now(UTC),
            outcome="matched",
            model_name="synthetic-model",
            model_version="test-1",
            confidence="0.99",
            similarity="0.88",
            margin="0.10",
            quality_metadata={"attendance_decision": {"status": "present"}},
        )
        db.add(recognition)
        db.flush()
        db.add(
            AttendanceRecord(
                session_id=attendance_session.id,
                student_id=students[0].id,
                recognition_event_id=recognition.id,
                status="present",
                source="face_recognition",
            )
        )
        ids = {
            "admin": user.id,
            "role": role.id,
            "session": attendance_session.id,
            "device": device.id,
            "present_student": students[0].id,
            "late_student": students[1].id,
            "absent_student": students[2].id,
        }

    try:
        yield factory, ids
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        if namespace_engine is not None:
            with namespace_engine.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
            namespace_engine.dispose()


def access_token(
    *, now: datetime | None = None, password_change_only: bool = False
) -> str:
    settings = AuthSettings(signing_secret="session-dashboard-test-secret-000000")
    token, _ = issue_access_token(
        UUID(int=9401),
        settings,
        password_change_only=password_change_only,
        now=now,
    )
    return token


def test_websocket_releases_database_before_waiting_on_snapshot_transport(
    dashboard_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = dashboard_database

    async def scenario() -> None:
        send_entered = asyncio.Event()
        allow_send = asyncio.Event()
        transmitted: list[str] = []

        class SlowTransport:
            async def accept(self) -> None:
                pass

            async def receive_json(self) -> dict[str, str]:
                return {"type": "authenticate", "access_token": access_token()}

            async def send_json(self, body: dict[str, object]) -> None:
                send_entered.set()
                await allow_send.wait()
                transmitted.append(json.dumps(body))

            async def receive_text(self) -> str:
                raise WebSocketDisconnect()

        with factory() as db:
            socket = cast(WebSocket, SlowTransport())
            task = asyncio.create_task(
                stream_session_updates(socket, ids["session"], db)
            )
            try:
                await asyncio.wait_for(send_entered.wait(), 2)
                assert not db.in_transaction()
            finally:
                allow_send.set()
                await asyncio.wait_for(task, 2)
            frame = json.loads(transmitted[0])
            assert frame["type"] == "snapshot"
            assert frame["data"]["summary"]["total_roster"] == 3

    asyncio.run(scenario())


def test_websocket_sends_safe_snapshot_and_updates_attendance_live(
    dashboard_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = dashboard_database
    with TestClient(app) as client:
        with client.websocket_connect(
            f"/api/v1/sessions/{ids['session']}/updates"
        ) as websocket:
            websocket.send_json(
                {"type": "authenticate", "access_token": access_token()}
            )
            first_message = websocket.receive_json()
            assert first_message["type"] == "snapshot"
            first = first_message["data"]
            assert first["summary"] == {
                "total_roster": 3,
                "present": 1,
                "late": 0,
                "excused": 0,
                "absent": 0,
                "not_present": 2,
            }
            assert first["recent_activity"][0]["student_name"] == "Siswa 1"
            assert first["devices"][0]["is_online"] is True
            assert not {"embedding", "image", "photo", "blob"} & set(first)

            with factory.begin() as db:
                db.add(
                    AttendanceRecord(
                        session_id=ids["session"],
                        student_id=ids["late_student"],
                        status="late",
                        source="manual",
                        recorded_at=datetime.now(UTC) + timedelta(seconds=1),
                    )
                )

            updated_message = websocket.receive_json()
            updated = updated_message["data"]
            assert updated["summary"] == {
                "total_roster": 3,
                "present": 1,
                "late": 1,
                "excused": 0,
                "absent": 0,
                "not_present": 1,
            }
            assert updated["recent_activity"][0]["student_name"] == "Siswa 2"
            assert updated["recent_activity"][0]["attendance_status"] == "late"
            assert "embedding" not in str(updated).lower()
            assert "image" not in str(updated).lower()


def test_device_heartbeat_marks_device_online_in_dashboard(
    dashboard_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = dashboard_database
    with factory.begin() as db:
        device = db.get(Device, ids["device"])
        assert device is not None
        device.last_seen_at = datetime.now(UTC) - timedelta(minutes=5)

    with TestClient(app) as client:
        response = client.post(f"/api/v1/devices/{ids['device']}/heartbeat")
        assert response.status_code == 200
        assert response.json()["device_id"] == str(ids["device"])
        with client.websocket_connect(
            f"/api/v1/sessions/{ids['session']}/updates"
        ) as websocket:
            websocket.send_json(
                {"type": "authenticate", "access_token": access_token()}
            )
            snapshot = websocket.receive_json()["data"]
            assert snapshot["devices"][0]["is_online"] is True


def test_websocket_rejects_invalid_authentication(
    dashboard_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = dashboard_database
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as disconnected:
            with client.websocket_connect(
                f"/api/v1/sessions/{ids['session']}/updates"
            ) as websocket:
                websocket.send_json(
                    {"type": "authenticate", "access_token": "invalid-token"}
                )
                websocket.receive_json()
    assert disconnected.value.code == 4401


def test_websocket_rejects_expired_access_token(
    dashboard_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = dashboard_database
    expired_token = access_token(now=datetime.now(UTC) - timedelta(hours=1))
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as disconnected:
            with client.websocket_connect(
                f"/api/v1/sessions/{ids['session']}/updates"
            ) as websocket:
                websocket.send_json(
                    {"type": "authenticate", "access_token": expired_token}
                )
                websocket.receive_json()
    assert disconnected.value.code == 4401


def test_websocket_rejects_bootstrap_password_change_token(
    dashboard_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    _, ids = dashboard_database
    restricted_token = access_token(password_change_only=True)
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as disconnected:
            with client.websocket_connect(
                f"/api/v1/sessions/{ids['session']}/updates"
            ) as websocket:
                websocket.send_json(
                    {"type": "authenticate", "access_token": restricted_token}
                )
                websocket.receive_json()
    assert disconnected.value.code == 4401


def test_poll_interval_prefers_canonical_env_and_clamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PRESENSI_ kanonis menang; warisan tetap jalan; rusak → 2 dtk; jepit 0.25–30."""
    from presensi_api.api.v1.routers.session_dashboard import _poll_interval_seconds

    monkeypatch.delenv("PRESENSI_SESSION_DASHBOARD_POLL_SECONDS", raising=False)
    monkeypatch.delenv("SESSION_DASHBOARD_POLL_SECONDS", raising=False)
    assert _poll_interval_seconds() == 2.0
    monkeypatch.setenv("SESSION_DASHBOARD_POLL_SECONDS", "5")
    assert _poll_interval_seconds() == 5.0
    monkeypatch.setenv("PRESENSI_SESSION_DASHBOARD_POLL_SECONDS", "3")
    assert _poll_interval_seconds() == 3.0
    monkeypatch.setenv("PRESENSI_SESSION_DASHBOARD_POLL_SECONDS", "not-a-number")
    monkeypatch.delenv("SESSION_DASHBOARD_POLL_SECONDS", raising=False)
    # Kanonis rusak + warisan kosong → fallback aman (warisan dihapus di atas).
    monkeypatch.setenv("SESSION_DASHBOARD_POLL_SECONDS", "bogus")
    assert _poll_interval_seconds() == 2.0
    monkeypatch.setenv("PRESENSI_SESSION_DASHBOARD_POLL_SECONDS", "100")
    assert _poll_interval_seconds() == 30.0
    monkeypatch.setenv("PRESENSI_SESSION_DASHBOARD_POLL_SECONDS", "0.01")
    assert _poll_interval_seconds() == 0.25


def test_commit_if_dirty_skips_write_transaction_on_read_only_poll() -> None:
    """Dashboard polls every ~2s per client; reads must not open writes."""
    from presensi_api.api.v1.routers.session_dashboard import _commit_if_dirty

    class StubSession:
        def __init__(self) -> None:
            self.committed = False
            self.rolled_back = False
            self.new: set[object] = set()
            self.dirty: set[object] = set()
            self.deleted: set[object] = set()

        def commit(self) -> None:
            self.committed = True

        def rollback(self) -> None:
            self.rolled_back = True

    clean = StubSession()
    _commit_if_dirty(clean)  # type: ignore[arg-type]
    assert clean.committed is False
    assert clean.rolled_back is True

    dirty = StubSession()
    dirty.new.add(object())
    _commit_if_dirty(dirty)  # type: ignore[arg-type]
    assert dirty.committed is True
    assert dirty.rolled_back is False


def test_dashboard_summary_separates_excused_absent_and_unmarked(
    dashboard_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = dashboard_database
    with factory.begin() as db:
        db.add(
            AttendanceRecord(
                session_id=ids["session"],
                student_id=ids["late_student"],
                status="excused",
                source="manual",
                recorded_at=datetime.now(UTC),
            )
        )
        db.add(
            AttendanceRecord(
                session_id=ids["session"],
                student_id=ids["absent_student"],
                status="absent",
                source="manual",
                recorded_at=datetime.now(UTC),
            )
        )
    with TestClient(app) as client:
        response = client.get(f"/api/v1/sessions/{ids['session']}/dashboard")
    assert response.status_code == 200
    assert response.json()["summary"] == {
        "total_roster": 3,
        "present": 1,
        "late": 0,
        "excused": 1,
        "absent": 1,
        "not_present": 0,
    }


def test_closed_session_counts_unrecorded_roster_as_absent(
    dashboard_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = dashboard_database
    with factory.begin() as db:
        attendance_session = db.get(AttendanceSession, ids["session"])
        assert attendance_session is not None
        attendance_session.status = "closed"

    with TestClient(app) as client:
        response = client.get(f"/api/v1/sessions/{ids['session']}/dashboard")

    assert response.status_code == 200
    assert response.json()["summary"] == {
        "total_roster": 3,
        "present": 1,
        "late": 0,
        "excused": 0,
        "absent": 2,
        "not_present": 0,
    }


@pytest.mark.parametrize("dashboard_database", ["postgresql"], indirect=True)
def test_dashboard_keeps_original_recognition_status_after_manual_correction(
    dashboard_database: tuple[sessionmaker[Session], dict[str, UUID]],
) -> None:
    factory, ids = dashboard_database
    now = datetime.now(UTC)
    with factory.begin() as db:
        session = db.get(AttendanceSession, ids["session"])
        assert session is not None
        session.opened_at = now - timedelta(minutes=2)
        schedule = db.get(PracticumSchedule, session.practicum_schedule_id)
        assert schedule is not None
        schedule.timezone_name = (
            "UTC" if time(0, 5) <= now.time() <= time(23, 50) else "Asia/Jakarta"
        )
    student = str(ids["late_student"])
    path = f"/api/v1/sessions/{ids['session']}"
    payload = {
        "event_id": str(uuid4()),
        "device_id": str(ids["device"]),
        "session_id": str(ids["session"]),
        "student_id": student,
        "outcome": "matched",
        "confidence": "0.95",
        "liveness_passed": True,
        "occurred_at": now.isoformat(),
        "model_name": "synthetic-model",
        "model_version": "test-1",
    }
    recognize_path = "/api/v1/attendance/recognition-events"
    with TestClient(app) as client:
        matched = client.post(recognize_path, json=payload)
        assert matched.status_code == 200, matched.text
        scan = matched.json()
        assert scan["attendance"]["status"] == "present"
        duplicate = client.post(
            recognize_path, json={**payload, "event_id": str(uuid4())}
        )
        assert duplicate.status_code == 200, duplicate.text
        skipped = duplicate.json()
        assert skipped["reason"] == "attendance_already_recorded"

        closed = client.post(f"{path}/close")
        assert closed.status_code == 200, closed.text
        corrected = client.post(
            f"/api/v1/attendance/sessions/{ids['session']}/manual-marks",
            json={
                "student_id": student,
                "status": "excused",
                "note": "Koreksi setelah daftar hadir diverifikasi.",
            },
        )
        assert corrected.status_code == 201, corrected.text
        final_record = corrected.json()["record"]
        assert final_record["recognition_event_id"] is None
        snapshot = client.get(f"{path}/dashboard")
        assert snapshot.status_code == 200, snapshot.text

    summary = snapshot.json()["summary"]
    assert summary["present"] == summary["excused"] == summary["absent"] == 1
    by_id = {row["id"]: row for row in snapshot.json()["recent_activity"]}
    original_activity = by_id[scan["recognition_event_id"]]
    assert original_activity["kind"] == "recognition"
    assert original_activity["attendance_status"] == "present"
    skipped_activity = by_id[skipped["recognition_event_id"]]
    assert skipped_activity["decision_reason"] == "attendance_already_recorded"
    assert skipped_activity["attendance_status"] is None
    correction_activity = by_id[final_record["id"]]
    assert correction_activity["kind"] == "attendance"
    assert correction_activity["attendance_status"] == "excused"
