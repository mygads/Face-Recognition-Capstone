"""Regresi: stream SSE kiosk ringan (agregat + sorotan, tanpa roster).

Catatan: httpx ASGITransport mem-buffer seluruh body sehingga tidak dapat
dipakai untuk membaca stream tak berujung. Test memakai endpoint langsung
(validasi + StreamingResponse) dan generator event secara langsung.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Generator
from datetime import UTC, datetime, tzinfo
from types import SimpleNamespace
from typing import Any, Literal, Self
from uuid import UUID

import httpx
import pytest
from fastapi import Request
from fastapi.responses import StreamingResponse
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import presensi_api.api.v1.routers.public_display as display_module
from presensi_api.api.errors import ApiProblem
from presensi_api.api.security.config import AuthSettings
from presensi_api.api.security.dependencies import (
    decode_display_token,
    get_auth_settings,
    issue_display_token,
)
from presensi_api.api.security.passwords import hash_password
from presensi_api.db.base import Base
from presensi_api.db.models import Device, KioskScreen, Laboratory
from presensi_api.db.session import get_db_session
from presensi_api.main import app

TEST_SETTINGS = AuthSettings(signing_secret="y" * 40)


@pytest.fixture
def stream_database(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[sessionmaker[Session], None, None]:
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
    app.dependency_overrides[get_auth_settings] = lambda: TEST_SETTINGS
    # Generator SSE memakai factory proses; arahkan ke sqlite uji.
    monkeypatch.setattr(display_module, "get_session_factory", lambda: factory)
    with factory.begin() as session:
        lab = Laboratory(
            code="LAB-SSE", name="Lab SSE", display_pin_hash=hash_password("1234")
        )
        session.add(lab)
        session.flush()
        device = Device(
            laboratory_id=lab.id,
            name="edge-pc-sse-01",
            device_type="edge_pc",
            deployment_profile="AI_EDGE",
        )
        session.add(device)
        session.flush()
        session.add(
            KioskScreen(
                device_id=device.id,
                laboratory_id=lab.id,
                display_name="Kiosk SSE",
                pin_hash=hash_password("9999"),
            )
        )
    yield factory
    app.dependency_overrides.clear()
    engine.dispose()


def _ids(factory: sessionmaker[Session]) -> tuple[str, str]:
    with factory() as session:
        lab = session.query(Laboratory).one()
        dev = session.query(Device).one()
        return str(lab.id), str(dev.id)


def _collect_first_event(
    gen: AsyncGenerator[str, None],
) -> tuple[str, dict[str, Any] | None]:
    async def run() -> tuple[str, dict[str, Any] | None]:
        async for raw in gen:
            for block in raw.split("\n\n"):
                if block.startswith("event: snapshot"):
                    for line in block.splitlines():
                        if line.startswith("data: "):
                            return "snapshot", json.loads(line[6:])
                if block.startswith("event: error"):
                    for line in block.splitlines():
                        if line.startswith("data: "):
                            return "error", json.loads(line[6:])
                    return "error", None
        raise AssertionError("stream berakhir tanpa event")

    return asyncio.run(run())


def test_lab_stream_rejects_bad_token_over_http(
    stream_database: sessionmaker[Session],
) -> None:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.get(
                "/api/v1/public/display/stream?token=salah-token-salah-token"
            )

    resp = asyncio.run(send())
    assert resp.status_code == 401, resp.text


def test_kiosk_stream_rejects_bad_token_over_http(
    stream_database: sessionmaker[Session],
) -> None:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.get(
                "/api/v1/public/kiosk-display/stream?token=salah-token-salah-token"
            )

    resp = asyncio.run(send())
    assert resp.status_code == 401, resp.text


def test_lab_endpoint_returns_event_stream(
    stream_database: sessionmaker[Session],
) -> None:
    lab_id, _ = _ids(stream_database)
    with stream_database() as session:
        lab = session.query(Laboratory).one()
        real_token, _ = issue_display_token("lab", lab.id, lab.id, TEST_SETTINGS)
        assert decode_display_token(real_token, TEST_SETTINGS) is not None
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
        response = display_module.stream_lab_display(
            request, session, TEST_SETTINGS, token=real_token
        )
    assert isinstance(response, StreamingResponse)
    assert response.media_type == "text/event-stream"


def test_lab_stream_emits_lightweight_snapshot(
    stream_database: sessionmaker[Session],
) -> None:
    lab_id, _ = _ids(stream_database)
    with stream_database() as session:
        lab = session.query(Laboratory).one()
        token, _ = issue_display_token("lab", lab.id, lab.id, TEST_SETTINGS)
        claims = decode_display_token(token, TEST_SETTINGS)
        assert claims is not None
        gen = display_module._live_event_generator(
            "lab", claims.subject_id, claims.laboratory_id
        )
        kind, snap = _collect_first_event(gen)
        asyncio.run(gen.aclose())
    assert lab_id == str(lab.id)
    assert kind == "snapshot"
    assert snap is not None
    assert snap["laboratory_id"] == lab_id
    assert "students" not in snap
    assert snap["total_roster"] == 0
    assert snap["waiting_count"] == 0
    assert snap["spotlight"] is None
    assert snap["server_time"]


def test_stream_emits_error_for_unknown_lab(
    stream_database: sessionmaker[Session],
) -> None:
    gen = display_module._live_event_generator("lab", UUID(int=1), UUID(int=2))
    kind, payload = _collect_first_event(gen)
    asyncio.run(gen.aclose())
    assert kind == "error"
    assert payload is not None
    assert payload.get("code") == "laboratory_not_found"


def test_stream_endpoints_reject_mismatched_kind(
    stream_database: sessionmaker[Session],
) -> None:
    with stream_database() as session:
        lab = session.query(Laboratory).one()
        device = session.query(Device).one()
        lab_token, _ = issue_display_token("lab", lab.id, lab.id, TEST_SETTINGS)
        kiosk_token, _ = issue_display_token("kiosk", device.id, lab.id, TEST_SETTINGS)
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
        with pytest.raises(ApiProblem):
            display_module.stream_lab_display(
                request, session, TEST_SETTINGS, token=kiosk_token
            )
        with pytest.raises(ApiProblem):
            display_module.stream_kiosk_display(
                request, session, TEST_SETTINGS, token=lab_token
            )
        response = display_module.stream_kiosk_display(
            request, session, TEST_SETTINGS, token=kiosk_token
        )
        assert isinstance(response, StreamingResponse)
        assert response.media_type == "text/event-stream"


def test_snapshot_digest_ignores_server_time() -> None:
    base = {
        "laboratory_id": "lab-1",
        "present_count": 1,
        "waiting_count": 2,
        "spotlight": None,
    }
    tick_a = {**base, "server_time": "2026-11-10T00:00:00+00:00"}
    tick_b = {**base, "server_time": "2026-11-10T00:00:01+00:00"}
    assert display_module._snapshot_digest(tick_a) == display_module._snapshot_digest(
        tick_b
    )
    changed = {**base, "present_count": 2, "server_time": tick_a["server_time"]}
    assert display_module._snapshot_digest(changed) != display_module._snapshot_digest(
        tick_a
    )


def _seed_kiosk_spotlight_scenario(
    factory: sessionmaker[Session],
    *,
    now: datetime | None = None,
    fresh_receipts: bool = False,
) -> tuple[Laboratory, list[Device]]:
    """Satu lab, dua perangkat, satu sesi aktif, record campur manual/kamera."""
    from datetime import time as dtime
    from datetime import timedelta
    from uuid import uuid4

    from presensi_api.db.models import (
        AttendanceRecord,
        AttendanceSession,
        Device,
        Laboratory,
        PracticumSchedule,
        RecognitionEvent,
        SchoolClass,
        SessionStudent,
        Student,
        User,
    )

    with factory.begin() as session:
        lab = session.query(Laboratory).one()
        dev_a = session.query(Device).one()
        dev_b = Device(
            laboratory_id=lab.id,
            name="edge-pc-sse-02",
            device_type="edge_pc",
            deployment_profile="AI_EDGE",
        )
        session.add(dev_b)
        session.flush()
        teacher = User(
            email="guru-kiosk@example.test",
            full_name="Guru Kiosk",
            password_hash="x",
        )
        session.add(teacher)
        session.flush()
        cls = SchoolClass(
            code="X-K", name="Kelas X K", grade=10, academic_year="2026-2027"
        )
        session.add(cls)
        session.flush()
        # Jendela jadwal dinamis mengikuti tanggal lokal Asia/Jakarta agar
        # sesi tidak dianggap kedaluwarsa oleh close_expired_sessions pada jam
        # berapa pun pengujian dijalankan (regresi flake time-of-day: window
        # statis 09:00-10:00 membuat sesi auto-closed bila dijalankan siang).
        from zoneinfo import ZoneInfo

        _tz = ZoneInfo("Asia/Jakarta")
        fixture_now = now or datetime.now(UTC)
        _local_today = fixture_now.astimezone(_tz).date()
        _day_start_utc = datetime.combine(
            _local_today, dtime(0, 0), tzinfo=_tz
        ).astimezone(UTC)
        _opened_candidate = fixture_now.replace(microsecond=0) - timedelta(minutes=30)
        opened_at = max(_opened_candidate, _day_start_utc + timedelta(minutes=1))
        sched = PracticumSchedule(
            class_id=cls.id,
            laboratory_id=lab.id,
            teacher_user_id=teacher.id,
            subject="Kimia",
            weekday=_local_today.weekday(),
            start_time=dtime(0, 0),
            end_time=dtime(23, 59, 59),
            timezone_name="Asia/Jakarta",
            effective_from=_local_today,
            is_active=True,
        )
        session.add(sched)
        session.flush()
        att = AttendanceSession(
            practicum_schedule_id=sched.id,
            opened_by_user_id=teacher.id,
            status="active",
            opened_at=opened_at,
            grace_period_minutes=20,
        )
        session.add(att)
        session.flush()
        s_cam_a = Student(student_number="K-A", full_name="Kamera A")
        s_cam_b = Student(student_number="K-B", full_name="Kamera B")
        s_man = Student(student_number="K-M", full_name="Manual M")
        session.add_all([s_cam_a, s_cam_b, s_man])
        session.flush()
        for s in (s_cam_a, s_cam_b, s_man):
            session.add(
                SessionStudent(
                    session_id=att.id,
                    student_id=s.id,
                    student_number_snapshot=s.student_number,
                    full_name_snapshot=s.full_name,
                )
            )
        session.flush()
        base = opened_at
        ev_a = RecognitionEvent(
            event_uuid=uuid4(),
            session_id=att.id,
            device_id=dev_a.id,
            recognized_student_id=s_cam_a.id,
            occurred_at=base + timedelta(minutes=5),
            outcome="matched",
            model_name="SFace",
            model_version="2021dec",
        )
        ev_b = RecognitionEvent(
            event_uuid=uuid4(),
            session_id=att.id,
            device_id=dev_b.id,
            recognized_student_id=s_cam_b.id,
            occurred_at=base + timedelta(minutes=6),
            outcome="matched",
            model_name="SFace",
            model_version="2021dec",
        )
        session.add_all([ev_a, ev_b])
        session.flush()
        session.add(
            AttendanceRecord(
                session_id=att.id,
                student_id=s_cam_a.id,
                recognition_event_id=ev_a.id,
                status="present",
                source="face_recognition",
                recorded_at=fixture_now
                if fresh_receipts
                else base + timedelta(minutes=5),
                occurred_at=base + timedelta(minutes=5),
            )
        )
        session.add(
            AttendanceRecord(
                session_id=att.id,
                student_id=s_cam_b.id,
                recognition_event_id=ev_b.id,
                status="present",
                source="face_recognition",
                recorded_at=fixture_now
                if fresh_receipts
                else base + timedelta(minutes=6),
                occurred_at=base + timedelta(minutes=6),
            )
        )
        # Manual TERBARU: tidak boleh membajak sorotan kiosk per-perangkat.
        session.add(
            AttendanceRecord(
                session_id=att.id,
                student_id=s_man.id,
                recognition_event_id=None,
                status="present",
                source="manual",
                recorded_at=base + timedelta(minutes=10),
            )
        )
    with factory() as session:
        lab = session.query(Laboratory).one()
        devs = session.query(Device).order_by(Device.name).all()
        return lab, devs


def test_kiosk_spotlight_only_own_device_scan(
    stream_database: sessionmaker[Session],
) -> None:
    lab, devs = _seed_kiosk_spotlight_scenario(stream_database, fresh_receipts=True)
    dev_a, dev_b = devs[0], devs[1]
    with stream_database() as session:
        lab_db = session.get(Laboratory, lab.id)
        assert lab_db is not None
        only_a = display_module._build_live_update(lab_db, session, device_id=dev_a.id)
        assert only_a.spotlight is not None
        assert only_a.spotlight.full_name == "Kamera A"
        assert only_a.spotlight.student_number == "K-A"
        assert only_a.spotlight.attendance_at != only_a.spotlight.recorded_at
        assert only_a.spotlight.source == "face_recognition"
        assert only_a.spotlight.recognition_event_id is not None
        only_b = display_module._build_live_update(lab_db, session, device_id=dev_b.id)
        assert only_b.spotlight is not None
        assert only_b.spotlight.full_name == "Kamera B"
        # Agregat tetap lab-wide meski sorotan per-perangkat.
        assert only_a.present_count == 3
        assert only_b.present_count == 3
        assert only_a.grace_period_minutes == 20


def test_active_kiosk_counts_use_one_snapshot(
    stream_database: sessionmaker[Session],
) -> None:
    from presensi_api.db.models import AttendanceRecord, SessionStudent, Student

    lab, devices = _seed_kiosk_spotlight_scenario(stream_database, fresh_receipts=True)
    with stream_database.begin() as session:
        manual = session.scalars(
            select(AttendanceRecord).where(AttendanceRecord.source == "manual")
        ).one()
        manual.status = "late"
        waiting = Student(student_number="K-W", full_name="Waiting W")
        session.add(waiting)
        session.flush()
        session.add(
            SessionStudent(
                session_id=manual.session_id,
                student_id=waiting.id,
                student_number_snapshot=waiting.student_number,
                full_name_snapshot=waiting.full_name,
            )
        )
    with stream_database() as session:
        lab_db = session.get(Laboratory, lab.id)
        assert lab_db is not None
        counts: list[str] = []
        connection = session.connection()

        def count_statements(
            _conn: Any, _cursor: Any, statement: str, *_args: Any
        ) -> None:
            normalized = statement.lower()
            if "count(" in normalized and (
                "session_students" in normalized or "attendance_records" in normalized
            ):
                counts.append(statement)

        event.listen(connection, "before_cursor_execute", count_statements)
        try:
            update = display_module._build_live_update(
                lab_db, session, device_id=devices[0].id
            )
        finally:
            event.remove(connection, "before_cursor_execute", count_statements)
        assert update.total_roster == 4
        assert (update.present_count, update.late_count, update.waiting_count) == (
            2,
            1,
            1,
        )
        assert update.spotlight is not None
        assert update.spotlight.full_name == "Kamera A"
        assert len(counts) == 1


def test_lab_spotlight_keeps_manual_with_source_and_grace(
    stream_database: sessionmaker[Session],
) -> None:
    lab, _devs = _seed_kiosk_spotlight_scenario(stream_database)
    with stream_database() as session:
        lab_db = session.get(Laboratory, lab.id)
        assert lab_db is not None
        lab_wide = display_module._build_live_update(lab_db, session, device_id=None)
        assert lab_wide.spotlight is not None
        # Manual terbaru tetap tampil di layar lab, tetapi berlabel manual.
        assert lab_wide.spotlight.full_name == "Manual M"
        assert lab_wide.spotlight.source == "manual"
        assert lab_wide.grace_period_minutes == 20


def test_kiosk_generator_uses_per_device_spotlight(
    stream_database: sessionmaker[Session],
) -> None:
    lab, devs = _seed_kiosk_spotlight_scenario(stream_database, fresh_receipts=True)
    dev_a = devs[0]
    with stream_database() as session:
        kiosk = session.query(KioskScreen).one()
        # Pastikan kiosk terikat ke perangkat pertama agar generator lolos.
        kiosk.device_id = dev_a.id
        session.commit()
        gen = display_module._live_event_generator("kiosk", dev_a.id, lab.id)
        kind, snap = _collect_first_event(gen)
        asyncio.run(gen.aclose())
    assert kind == "snapshot"
    assert snap is not None
    assert snap["spotlight"] is not None
    assert snap["spotlight"]["full_name"] == "Kamera A"
    assert snap["spotlight"]["source"] == "face_recognition"
    assert snap["grace_period_minutes"] == 20
    token, _ = issue_display_token("kiosk", dev_a.id, lab.id, TEST_SETTINGS)
    poll = _http_get(
        "/api/v1/public/kiosk-display", headers={"Authorization": f"Bearer {token}"}
    )
    assert poll.status_code == 200
    assert poll.json()["spotlight"] == snap["spotlight"]


def _http_get(path: str, **kwargs):  # type: ignore[no-untyped-def]
    cookies = kwargs.pop("cookies", None)

    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            cookies=cookies,
        ) as client:
            return await client.get(path, **kwargs)

    return asyncio.run(send())


def test_kiosk_repeat_is_short_lived_device_bound_and_idempotent(
    stream_database: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta
    from decimal import Decimal
    from uuid import uuid4

    from presensi_api import attendance_decision, session_lifecycle
    from presensi_api.api.security.device_credentials import AuthenticatedDevice
    from presensi_api.api.v1.routers.device_runtime import device_recognition_event
    from presensi_api.api.v1.schemas.attendance import RecognitionEventRequest
    from presensi_api.db.models import (
        AttendanceRecord,
        AttendanceSession,
        SessionStudent,
        Student,
    )

    clock = [datetime(2026, 11, 1, 5, tzinfo=UTC)]

    class FrozenRepeatClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            value = cls.fromtimestamp(clock[0].timestamp(), tz or UTC)
            return value if tz is not None else value.replace(tzinfo=None)

    for module in (attendance_decision, session_lifecycle, display_module):
        monkeypatch.setattr(module, "datetime", FrozenRepeatClock)
    notified: list[UUID] = []
    monkeypatch.setattr(attendance_decision, "notify_display_changed", notified.append)
    lab, devices = _seed_kiosk_spotlight_scenario(stream_database, now=clock[0])
    device_a, device_b = devices
    with stream_database.begin() as session:
        session.add(
            KioskScreen(
                device_id=device_b.id,
                laboratory_id=lab.id,
                display_name="Kiosk B",
                pin_hash=hash_password("2222"),
            )
        )
        # Paired kiosk shows the roster snapshot, not live master data.
        student = session.query(Student).filter_by(student_number="K-A").one()
        active = session.query(AttendanceSession).one()
        snapshot_student = session.get(
            SessionStudent, {"session_id": active.id, "student_id": student.id}
        )
        assert snapshot_student is not None
        snapshot_student.full_name_snapshot = "Kamera Nama Asli"
        mark = session.query(AttendanceRecord).filter_by(student_id=student.id).one()
        original_recorded_at = session_lifecycle.as_utc(mark.recorded_at).isoformat()
        original_attendance_at = session_lifecycle.as_utc(
            mark.occurred_at or mark.recorded_at
        ).isoformat()
        request = RecognitionEventRequest(
            event_id=uuid4(),
            device_id=device_a.id,
            session_id=active.id,
            student_id=student.id,
            outcome="matched",
            similarity=Decimal("0.85"),
            occurred_at=clock[0],
            model_name="SFace",
            model_version="2021dec",
        )

    with stream_database() as session:
        actor = session.get(Device, device_a.id)
        assert actor is not None
        principal = AuthenticatedDevice(device=actor, used_current_credential=True)
        first = device_recognition_event(device_a.id, request, principal, session)
        assert first.decision == "no_attendance"
        assert first.reason == "attendance_already_recorded"
        assert first.attendance is None
        assert session.query(AttendanceRecord).count() == 3
        assert notified == [lab.id]

    token_a, _ = issue_display_token("kiosk", device_a.id, lab.id, TEST_SETTINGS)
    token_b, _ = issue_display_token("kiosk", device_b.id, lab.id, TEST_SETTINGS)
    token_lab, _ = issue_display_token("lab", lab.id, lab.id, TEST_SETTINGS)
    url = "/api/v1/public/kiosk-display"

    def get_snapshot(token: str) -> dict[str, Any]:
        response = _http_get(url, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200, response.text
        payload: dict[str, Any] = response.json()
        return payload

    first_observed = clock[0].isoformat()
    kiosk_a = get_snapshot(token_a)
    assert kiosk_a["server_time"] == first_observed
    assert kiosk_a["spotlight"] == {
        "full_name": "Kamera Nama Asli",
        "student_number": "K-A",
        "attendance_at": original_attendance_at,
        "status": "present",
        "recorded_at": original_recorded_at,
        "recognition_event_id": str(first.recognition_event_id),
        "source": "face_recognition",
        "already_recorded": True,
        "observed_at": first_observed,
    }
    assert get_snapshot(token_b)["spotlight"] is None
    assert _http_get(url).status_code == 401
    wrong_kind = _http_get(url, headers={"Authorization": f"Bearer {token_lab}"})
    assert wrong_kind.status_code == 401
    lab_snapshot = _http_get(
        "/api/v1/public/display", headers={"Authorization": f"Bearer {token_lab}"}
    )
    assert lab_snapshot.status_code == 200
    assert "spotlight" not in lab_snapshot.json()

    stream = display_module._live_event_generator("kiosk", device_a.id, lab.id)
    kind, live = _collect_first_event(stream)
    asyncio.run(stream.aclose())
    assert kind == "snapshot"
    assert live is not None
    assert live["spotlight"] == kiosk_a["spotlight"]
    assert live["present_count"] == 3

    clock[0] += timedelta(seconds=2)
    with stream_database() as session:
        actor = session.get(Device, device_a.id)
        assert actor is not None
        principal = AuthenticatedDevice(device=actor, used_current_credential=True)
        second = device_recognition_event(device_a.id, request, principal, session)
        assert second.replayed is True
        assert second.recognition_event_id == first.recognition_event_id
        assert notified == [lab.id]
    assert get_snapshot(token_a)["spotlight"]["observed_at"] == first_observed
    clock[0] += timedelta(seconds=2)
    assert get_snapshot(token_a)["spotlight"] is None

    expired_token, _ = issue_display_token(
        "kiosk",
        device_a.id,
        lab.id,
        TEST_SETTINGS,
        now=datetime.now(UTC) - timedelta(hours=13),
    )
    expired = _http_get(url, headers={"Authorization": f"Bearer {expired_token}"})
    assert expired.status_code == 401


@pytest.mark.parametrize(
    ("case", "offset"),
    [
        ("manual", 0),
        ("other_camera", 0),
        ("stale", -5),
        ("future", 1),
        ("ambiguous", 0),
        ("liveness_failed", 0),
        ("closed_session", 0),
    ],
)
def test_kiosk_repeat_does_not_show_invalid_or_unrelated_sightings(
    stream_database: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    offset: int,
) -> None:
    from datetime import timedelta
    from decimal import Decimal
    from uuid import uuid4

    from presensi_api import attendance_decision, session_lifecycle
    from presensi_api.api.security.device_credentials import AuthenticatedDevice
    from presensi_api.api.v1.routers.device_runtime import device_recognition_event
    from presensi_api.api.v1.schemas.attendance import RecognitionEventRequest
    from presensi_api.db.models import AttendanceRecord, AttendanceSession, Student

    fixed_now = datetime(2026, 11, 1, 5, tzinfo=UTC)

    class FrozenRepeatClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            value = cls.fromtimestamp(fixed_now.timestamp(), tz or UTC)
            return value if tz is not None else value.replace(tzinfo=None)

    for module in (attendance_decision, session_lifecycle, display_module):
        monkeypatch.setattr(module, "datetime", FrozenRepeatClock)
    lab, devices = _seed_kiosk_spotlight_scenario(stream_database, now=fixed_now)
    device = devices[0]
    student_number = {"manual": "K-M", "other_camera": "K-B"}.get(case, "K-A")
    with stream_database() as session:
        student = session.query(Student).filter_by(student_number=student_number).one()
        active = session.query(AttendanceSession).one()
        actor = session.get(Device, device.id)
        assert actor is not None
        if case == "closed_session":
            active.status = "closed"
            active.closed_at = fixed_now
            session.commit()
        request = RecognitionEventRequest(
            event_id=uuid4(),
            device_id=device.id,
            session_id=active.id,
            student_id=student.id,
            outcome="ambiguous" if case == "ambiguous" else "matched",
            similarity=Decimal("0.85"),
            liveness_passed=False if case == "liveness_failed" else None,
            occurred_at=fixed_now + timedelta(seconds=offset),
            model_name="SFace",
            model_version="2021dec",
        )
        result = device_recognition_event(
            device.id,
            request,
            AuthenticatedDevice(device=actor, used_current_credential=True),
            session,
        )
        assert result.decision == "no_attendance"
        assert session.query(AttendanceRecord).count() == 3
    token, _ = issue_display_token("kiosk", device.id, lab.id, TEST_SETTINGS)
    response = _http_get(
        "/api/v1/public/kiosk-display", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["spotlight"] is None


def test_lab_snapshot_accepts_bearer_header_without_query(
    stream_database: sessionmaker[Session],
) -> None:
    with stream_database() as session:
        lab = session.query(Laboratory).one()
        token, _ = issue_display_token("lab", lab.id, lab.id, TEST_SETTINGS)
    resp = _http_get(
        "/api/v1/public/display", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Default light=True: hitungan tetap ada, roster tidak keluar untuk kiosk.
    assert body["laboratory_id"] == str(lab.id)
    assert body["students"] == []
    assert body["total_roster"] == 0


def test_lab_snapshot_accepts_cookie_without_query(
    stream_database: sessionmaker[Session],
) -> None:
    with stream_database() as session:
        lab = session.query(Laboratory).one()
        token, _ = issue_display_token("lab", lab.id, lab.id, TEST_SETTINGS)
    resp = _http_get("/api/v1/public/display", cookies={"display_token": token})
    assert resp.status_code == 200, resp.text
    assert resp.json()["laboratory_id"] == str(lab.id)


def test_lab_snapshot_rejects_missing_token(
    stream_database: sessionmaker[Session],
) -> None:
    del stream_database
    resp = _http_get("/api/v1/public/display")
    assert resp.status_code == 401, resp.text


def test_lab_snapshot_light_false_includes_students_key(
    stream_database: sessionmaker[Session],
) -> None:
    with stream_database() as session:
        lab = session.query(Laboratory).one()
        token, _ = issue_display_token("lab", lab.id, lab.id, TEST_SETTINGS)
    resp = _http_get(
        "/api/v1/public/display?light=false",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    assert "students" in resp.json()


def test_stream_rejects_mismatched_kind_over_header(
    stream_database: sessionmaker[Session],
) -> None:
    with stream_database() as session:
        lab = session.query(Laboratory).one()
        kiosk_token, _ = issue_display_token(
            "kiosk", UUID(int=0), lab.id, TEST_SETTINGS
        )
    del lab
    resp = _http_get(
        "/api/v1/public/display/stream",
        headers={"Authorization": f"Bearer {kiosk_token}"},
    )
    assert resp.status_code == 401, resp.text


def test_notify_wakes_generator_without_waiting_safety_tick(
    stream_database: sessionmaker[Session],
) -> None:
    """Push in-process membangunkan generator (<5 dtk, bukan 10 dtk safety)."""
    import threading
    import time

    from presensi_api.display_notify import notify_display_changed

    with stream_database() as session:
        lab = session.query(Laboratory).one()
        lab_id = str(lab.id)
        token, _ = issue_display_token("lab", lab.id, lab.id, TEST_SETTINGS)
        claims = decode_display_token(token, TEST_SETTINGS)
        assert claims is not None
        subject_id, laboratory_id = claims.subject_id, claims.laboratory_id

    def deactivate_and_notify() -> None:
        time.sleep(0.3)
        with stream_database() as inner:
            target = inner.query(Laboratory).one()
            target.is_active = False
            inner.commit()
        notify_display_changed()

    async def scenario() -> tuple[tuple[str, Any], tuple[str, Any], float]:
        gen = display_module._live_event_generator("lab", subject_id, laboratory_id)
        try:
            first = await _collect_awaited(gen)
            worker = threading.Thread(target=deactivate_and_notify)
            started = time.monotonic()
            worker.start()
            try:
                second = await asyncio.wait_for(_collect_awaited(gen), timeout=5)
            finally:
                worker.join()
            return first, second, time.monotonic() - started
        finally:
            await gen.aclose()

    async def _collect_awaited(
        gen: Any,
    ) -> tuple[str, dict[str, Any] | None]:
        async for raw in gen:
            for block in raw.split("\n\n"):
                if block.startswith("event: snapshot"):
                    for line in block.splitlines():
                        if line.startswith("data: "):
                            return "snapshot", json.loads(line[6:])
                    return "snapshot", None
                if block.startswith("event: error"):
                    for line in block.splitlines():
                        if line.startswith("data: "):
                            return "error", json.loads(line[6:])
                    return "error", None
        raise AssertionError("stream berakhir tanpa event")

    (kind, _), (kind2, payload), elapsed = asyncio.run(scenario())
    assert kind == "snapshot"
    assert kind2 == "error"
    assert payload is not None and payload.get("code") == "laboratory_not_found"
    assert elapsed < 5, "generator tidak dibangunkan push"
    assert lab_id


@pytest.mark.parametrize("kind", ["lab", "kiosk"])
def test_idle_stream_emits_pings_without_duplicate_snapshot(
    kind: Literal["lab", "kiosk"],
    stream_database: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import presensi_api.display_notify as notify_module

    lab_text, device_text = _ids(stream_database)
    laboratory_id = UUID(lab_text)
    subject_id = laboratory_id if kind == "lab" else UUID(device_text)
    elapsed = 0.0
    initial_clock = 120.0
    built = 0
    build = display_module._build_live_update

    async def wait_idle(version: int, timeout: float, selected_lab: UUID) -> int:
        nonlocal elapsed
        assert timeout == 1.0
        assert selected_lab == laboratory_id
        elapsed += timeout
        assert elapsed <= 30.0, "stream tidak mengirim ping saat idle"
        return version

    def count_builds(
        lab: Laboratory, db: Session, *, device_id: UUID | None = None
    ) -> Any:
        nonlocal built
        built += 1
        return build(lab, db, device_id=device_id)

    monkeypatch.setattr(notify_module, "wait_for_display_version_async", wait_idle)
    monkeypatch.setattr(
        display_module,
        "time",
        SimpleNamespace(monotonic=lambda: initial_clock + elapsed),
    )
    monkeypatch.setattr(display_module, "_build_live_update", count_builds)

    async def scenario() -> None:
        stream = display_module._live_event_generator(kind, subject_id, laboratory_id)
        try:
            assert (await anext(stream)).startswith("event: snapshot\n")
            assert await anext(stream) == ": ping\n\n"
            assert elapsed == 14.0
            assert await anext(stream) == ": ping\n\n"
            assert elapsed == 29.0
        finally:
            await stream.aclose()

    asyncio.run(scenario())
    assert built == 3  # Initial query and the two safety refreshes at 10 and 20 s.


def test_two_lab_streams_are_isolated(
    stream_database: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A valid PostgreSQL notification for lab A must not rebuild lab B.

    Catatan: pembatalan `__anext__` diserap generator (except CancelledError
    -> break), jadi ketiadaan event B tidak boleh diassert via
    `wait_for(..., TimeoutError)`. Sebagai gantinya B dikoleksi task latar
    dan hitungannya dibandingkan sebelum/sesudah jeda.
    """
    from presensi_api.display_notify import handle_pg_notification

    with stream_database.begin() as session:
        lab_b = Laboratory(
            code="LAB-SSE-B",
            name="Lab SSE B",
            display_pin_hash=hash_password("1234"),
        )
        session.add(lab_b)
        session.flush()
        session.add(
            Device(
                laboratory_id=lab_b.id,
                name="edge-pc-sse-B",
                device_type="edge_pc",
                deployment_profile="AI_EDGE",
            )
        )
    with stream_database() as session:
        lab_a = session.query(Laboratory).filter_by(code="LAB-SSE").one()
        lab_b = session.query(Laboratory).filter_by(code="LAB-SSE-B").one()
        lab_a_id, lab_b_id = lab_a.id, lab_b.id

    builds: list[UUID] = []
    original_update = display_module._build_live_update

    def track_snapshot(
        lab: Laboratory, db: Session, *, device_id: UUID | None = None
    ) -> Any:
        builds.append(lab.id)
        return original_update(lab, db, device_id=device_id)

    monkeypatch.setattr(display_module, "_build_live_update", track_snapshot)

    def parse_event(raw: str) -> tuple[str, dict[str, Any] | None] | None:
        for block in raw.split("\n\n"):
            if block.startswith("event: snapshot"):
                for line in block.splitlines():
                    if line.startswith("data: "):
                        return "snapshot", json.loads(line[6:])
                return "snapshot", None
            if block.startswith("event: error"):
                for line in block.splitlines():
                    if line.startswith("data: "):
                        return "error", json.loads(line[6:])
                return "error", None
        return None

    async def next_event(
        gen: Any,
    ) -> tuple[str, dict[str, Any] | None]:
        async for raw in gen:
            parsed = parse_event(raw)
            if parsed is not None:
                return parsed
        raise AssertionError("stream berakhir tanpa event")

    async def scenario() -> None:
        gen_a = display_module._live_event_generator("lab", lab_a_id, lab_a_id)
        gen_b = display_module._live_event_generator("lab", lab_b_id, lab_b_id)
        b_events: list[tuple[str, dict[str, Any] | None]] = []

        async def collect_b() -> None:
            async for raw in gen_b:
                parsed = parse_event(raw)
                if parsed is not None:
                    b_events.append(parsed)

        task_b = asyncio.create_task(collect_b())
        try:
            kind_a, snap_a = await asyncio.wait_for(next_event(gen_a), timeout=5)
            assert kind_a == "snapshot"
            assert snap_a is not None
            # Tunggu snapshot pertama B (generator emit langsung di tick 0).
            for _ in range(100):
                if b_events:
                    break
                await asyncio.sleep(0.05)
            assert b_events, "generator lab B tidak emit snapshot awal"
            assert b_events[0][0] == "snapshot"
            assert b_events[0][1] is not None
            assert b_events[0][1]["laboratory_name"] != snap_a["laboratory_name"]
            with stream_database() as inner:
                target = inner.get(Laboratory, lab_a_id)
                assert target is not None
                target.name = "Lab SSE A Renamed"
                inner.commit()
            handle_pg_notification(str(lab_a_id))
            kind_a2, snap_a2 = await asyncio.wait_for(next_event(gen_a), timeout=5)
            assert kind_a2 == "snapshot"
            assert snap_a2 is not None
            assert snap_a2["laboratory_name"] == "Lab SSE A Renamed"
            # Under the ten-second safety tick, B should neither rebuild
            # its SQL snapshot nor emit another event.
            seen = len(b_events)
            await asyncio.sleep(1.5)
            assert len(b_events) == seen, f"kebocoran antar-lab: {b_events[seen:]}"
            assert builds.count(lab_a_id) == 2
            assert builds.count(lab_b_id) == 1
        finally:
            task_b.cancel()
            try:
                await task_b
            except (asyncio.CancelledError, StopAsyncIteration):
                pass
            await gen_a.aclose()
            await gen_b.aclose()

    asyncio.run(scenario())


def test_kiosk_spotlight_drops_ai_record_after_manual_edit(
    stream_database: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regresi P0 provenance: record AI yang diedit manual (source manual,
    event dilepas) tidak lagi tampil sebagai sorotan scan kios perangkat,
    tetapi tetap tampil di layar lab berlabel manual."""
    from presensi_api import attendance_manual, session_lifecycle
    from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
    from presensi_api.api.v1.schemas.attendance import ManualMarkRequest
    from presensi_api.attendance_manual import mark_manual_attendance
    from presensi_api.db.models import AttendanceSession, Student, User

    # At 00:01 WIB the original clock-dependent seed put the competing
    # record at 00:11, in the future; the intended edit could not be latest.
    fixed_now = datetime(2026, 11, 1, 5, tzinfo=UTC)  # 12:00 WIB

    class FrozenSpotlightClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            value = cls.fromtimestamp(fixed_now.timestamp(), tz or UTC)
            return value if tz is not None else value.replace(tzinfo=None)

    for module in (attendance_manual, session_lifecycle, display_module):
        monkeypatch.setattr(module, "datetime", FrozenSpotlightClock)
    lab, devs = _seed_kiosk_spotlight_scenario(stream_database, now=fixed_now)
    dev_a = devs[0]
    with stream_database() as session:
        teacher = session.query(User).filter_by(email="guru-kiosk@example.test").one()
        cam_a = session.query(Student).filter_by(student_number="K-A").one()
        cam_a_id = cam_a.id
        att = session.query(AttendanceSession).one()
        session_id = att.id
    principal = AuthenticatedUser(
        id=teacher.id,
        email=teacher.email,
        full_name="Guru Kiosk",
        roles=frozenset({RoleCode.TEACHER}),
    )
    with stream_database() as session:
        record = mark_manual_attendance(
            session,
            session_id,
            ManualMarkRequest(
                student_id=cam_a_id,
                status="late",
                note="Koreksi keterlambatan oleh guru.",
            ),
            principal,
        )
        assert record.source == "manual"
        assert record.recognition_event_id is None
    with stream_database() as session:
        lab_db = session.get(Laboratory, lab.id)
        assert lab_db is not None
        # Perangkat A: sorotan scan-nya hilang (record AI dilepas).
        only_a = display_module._build_live_update(lab_db, session, device_id=dev_a.id)
        assert only_a.spotlight is None or (
            only_a.spotlight.full_name != "Kamera A"
            or only_a.spotlight.source != "face_recognition"
        )
        # Lab-wide: record editan (terbaru) tetap tampil, berlabel manual.
        lab_wide = display_module._build_live_update(lab_db, session, device_id=None)
        assert lab_wide.spotlight is not None
        assert lab_wide.spotlight.full_name == "Kamera A"
        assert lab_wide.spotlight.source == "manual"
        assert lab_wide.spotlight.recognition_event_id is None
