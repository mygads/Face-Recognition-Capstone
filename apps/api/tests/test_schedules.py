from __future__ import annotations

import asyncio
import os
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.roles import AuthenticatedUser, Permission, RoleCode
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AttendanceSession,
    Laboratory,
    PracticumSchedule,
    Role,
    User,
    UserRole,
)
from presensi_api.db.seed_roles import seed_roles
from presensi_api.db.session import get_db_session
from presensi_api.main import app


@pytest.fixture
def api_database(
    request: pytest.FixtureRequest,
) -> Generator[sessionmaker[Session], None, None]:
    namespace_engine = None
    schema = f"staged_schedules_{uuid4().hex}"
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
    admin = AuthenticatedUser(
        id=UUID(int=42),
        email="admin@example.test",
        full_name="Test Admin",
        roles=frozenset({RoleCode.ADMIN}),
    )
    app.dependency_overrides[get_current_user] = lambda: admin
    with factory.begin() as session:
        seed_roles(session)
        teacher_role = session.scalar(select(Role).where(Role.code == "TEACHER"))
        assert teacher_role is not None
        teacher = User(
            id=UUID(int=43),
            email="teacher@example.test",
            full_name="Test Teacher",
            password_hash="unused-test-hash",
        )
        other_teacher = User(
            id=UUID(int=44),
            email="teacher2@example.test",
            full_name="Second Teacher",
            password_hash="unused-test-hash",
        )
        session.add_all([teacher, other_teacher])
        session.flush()
        session.add_all(
            [
                UserRole(user_id=teacher.id, role_id=teacher_role.id),
                UserRole(user_id=other_teacher.id, role_id=teacher_role.id),
            ]
        )
    try:
        yield factory
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        if namespace_engine is not None:
            with namespace_engine.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
            namespace_engine.dispose()


def request(
    method: str,
    path: str,
    body: dict[str, object] | None = None,
    *,
    raise_app_exceptions: bool = True,
) -> httpx.Response:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=app, raise_app_exceptions=raise_app_exceptions
            ),
            base_url="http://testserver",
        ) as client:
            return await client.request(method, path, json=body)

    return asyncio.run(send())


def setup_master_data() -> tuple[
    dict[str, str], dict[str, str], dict[str, dict[str, str]]
]:
    class_a = request(
        "POST",
        "/api/v1/classes",
        {
            "code": "X-A",
            "name": "Kelas X A",
            "grade": 10,
            "academic_year": "2026-2027",
        },
    ).json()
    class_b = request(
        "POST",
        "/api/v1/classes",
        {
            "code": "X-B",
            "name": "Kelas X B",
            "grade": 10,
            "academic_year": "2026-2027",
        },
    ).json()
    lab_a = request(
        "POST", "/api/v1/laboratories", {"code": "LAB-A", "name": "Lab A"}
    ).json()
    lab_b = request(
        "POST", "/api/v1/laboratories", {"code": "LAB-B", "name": "Lab B"}
    ).json()
    return class_a, class_b, {"a": lab_a, "b": lab_b}


def payload(
    class_id: str,
    laboratory_id: str,
    teacher_id: str,
    *,
    start_time: str = "09:00",
    end_time: str = "10:00",
    effective_from: str = "2026-09-01",
    effective_through: str | None = "2026-09-30",
    weekday: int = 1,
) -> dict[str, object]:
    result: dict[str, object] = {
        "class_id": class_id,
        "laboratory_id": laboratory_id,
        "teacher_user_id": teacher_id,
        "subject": "Praktikum Sintetis",
        "weekday": weekday,
        "start_time": start_time,
        "end_time": end_time,
        "timezone_name": "Asia/Jakarta",
        "effective_from": effective_from,
    }
    if effective_through is not None:
        result["effective_through"] = effective_through
    return result


def upcoming_weekday(day: int, start: date | None = None) -> date:
    reference = start or datetime.now(ZoneInfo("Asia/Jakarta")).date()
    return reference + timedelta(days=(day - reference.weekday()) % 7)


@pytest.mark.parametrize("operation", ["create", "update"])
def test_schedule_conflict_requires_a_shared_occurrence(
    api_database: sessionmaker[Session], operation: str
) -> None:
    class_a, class_b, labs = setup_master_data()
    # The original Tuesday schedule meets on Sep 1, but not Sep 7 (Monday).
    original = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            str(UUID(int=43)),
            effective_from="2026-09-01",
            effective_through="2026-09-07",
        ),
    )
    assert original.status_code == 201, original.text
    candidate = payload(
        class_b["id"],
        labs["a"]["id"],
        str(UUID(int=44)),
        effective_from="2026-09-07",
        effective_through="2026-09-08",
    )
    if operation == "create":
        result = request("POST", "/api/v1/schedules", candidate)
        assert result.status_code == 201, result.text
    else:
        following = request(
            "POST", "/api/v1/schedules", {**candidate, "effective_from": "2026-09-08"}
        )
        assert following.status_code == 201, following.text
        result = request(
            "PATCH",
            f"/api/v1/schedules/{following.json()['id']}",
            {"effective_from": "2026-09-07"},
        )
        assert result.status_code == 200, result.text
    assert result.json()["effective_from"] == "2026-09-07"

    # Move just the original end date to include Tuesday Sep 8. Now both
    # schedules would meet in the same lab, so the real conflict remains.
    conflict = request(
        "PATCH",
        f"/api/v1/schedules/{original.json()['id']}",
        {"effective_through": "2026-09-08"},
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "schedule_conflict"
    with api_database() as db:
        row = db.get(PracticumSchedule, UUID(original.json()["id"]))
        assert row is not None
        assert row.effective_through == date(2026, 9, 7)


def test_moving_schedule_notifies_previous_and_next_lab_only(
    api_database: sessionmaker[Session],
) -> None:
    from presensi_api.display_notify import current_display_version

    klass, _, labs = setup_master_data()
    opened = request(
        "POST",
        "/api/v1/schedules",
        payload(klass["id"], labs["a"]["id"], str(UUID(int=43))),
    )
    assert opened.status_code == 201, opened.text
    with api_database.begin() as db:
        unrelated = Laboratory(code="MOVE-C", name="Unrelated Lab")
        db.add(unrelated)
        db.flush()
        laboratory_ids = UUID(labs["a"]["id"]), UUID(labs["b"]["id"]), unrelated.id
    path = f"/api/v1/schedules/{opened.json()['id']}"

    left_id, right_id, unrelated_id = laboratory_ids
    versions_before = tuple(
        current_display_version(lab_id) for lab_id in laboratory_ids
    )
    moved = request("PATCH", path, {"laboratory_id": str(right_id)})
    assert moved.status_code == 200, moved.text
    assert current_display_version(left_id) > versions_before[0]
    assert current_display_version(right_id) > versions_before[1]
    assert current_display_version(unrelated_id) == versions_before[2]


def test_schedule_conflict_detection_and_filters(
    api_database: sessionmaker[Session],
) -> None:
    class_a, class_b, labs = setup_master_data()
    teacher_a = str(UUID(int=43))
    teacher_b = str(UUID(int=44))

    created = request(
        "POST",
        "/api/v1/schedules",
        payload(class_a["id"], labs["a"]["id"], teacher_a),
    )
    assert created.status_code == 201
    assert created.json()["class_name"] == "Kelas X A"
    assert created.json()["laboratory_name"] == "Lab A"
    schedule_id = created.json()["id"]

    # A room overlap conflicts even when class and teacher differ.
    room_conflict = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_b["id"],
            labs["a"]["id"],
            teacher_b,
            start_time="09:30",
            end_time="10:30",
        ),
    )
    assert room_conflict.status_code == 409
    assert room_conflict.json()["error"]["code"] == "schedule_conflict"

    teacher_conflict = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_b["id"],
            labs["b"]["id"],
            teacher_a,
            start_time="09:30",
            end_time="10:30",
        ),
    )
    assert teacher_conflict.status_code == 409
    class_conflict = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["b"]["id"],
            teacher_b,
            start_time="09:30",
            end_time="10:30",
        ),
    )
    assert class_conflict.status_code == 409

    deactivated = request(
        "PATCH", f"/api/v1/schedules/{schedule_id}", {"is_active": False}
    )
    assert deactivated.status_code == 200
    assert deactivated.json()["is_active"] is False
    replacement = request(
        "POST",
        "/api/v1/schedules",
        payload(class_a["id"], labs["a"]["id"], teacher_a),
    )
    assert replacement.status_code == 201

    # An adjacent slot is allowed, and so is the same slot after the old date window.
    adjacent = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_a,
            start_time="10:00",
            end_time="11:00",
        ),
    )
    assert adjacent.status_code == 201
    later = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_a,
            effective_from="2026-10-01",
            effective_through="2026-10-31",
        ),
    )
    assert later.status_code == 201

    updated = request(
        "PATCH",
        f"/api/v1/schedules/{schedule_id}",
        {"subject": "Praktikum Biologi"},
    )
    assert updated.status_code == 200
    listed = request("GET", "/api/v1/schedules?search=biologi&weekday=1")
    assert listed.status_code == 200
    assert listed.json()["pagination"]["total"] == 1


def test_schedule_validates_references_time_and_teacher_scope(
    api_database: sessionmaker[Session],
) -> None:
    class_a, _, labs = setup_master_data()
    good = payload(class_a["id"], labs["a"]["id"], str(UUID(int=43)))

    unknown_zone = {**good, "timezone_name": "Mars/Olympus"}
    assert request("POST", "/api/v1/schedules", unknown_zone).status_code == 422
    reversed_time = {**good, "start_time": "11:00", "end_time": "10:00"}
    assert request("POST", "/api/v1/schedules", reversed_time).status_code == 422

    teacher_principal = AuthenticatedUser(
        id=UUID(int=43),
        email="teacher@example.test",
        full_name="Test Teacher",
        roles=frozenset({RoleCode.TEACHER}),
    )
    app.dependency_overrides[get_current_user] = lambda: teacher_principal
    self_schedule = request("POST", "/api/v1/schedules", good)
    assert self_schedule.status_code == 201
    own_list = request("GET", "/api/v1/schedules")
    assert own_list.json()["pagination"]["total"] == 1
    other_assignment = request(
        "POST",
        "/api/v1/schedules",
        payload(class_a["id"], labs["a"]["id"], str(UUID(int=44))),
    )
    assert other_assignment.status_code == 403


def test_duplicate_schedule_creates_numbered_one_meeting_per_week_and_splits_source(
    api_database: sessionmaker[Session],
) -> None:
    class_a, _, labs = setup_master_data()
    teacher_id = str(UUID(int=43))
    today = datetime.now(ZoneInfo("Asia/Jakarta")).date()
    first_duplicate_date = upcoming_weekday(1, today) + timedelta(days=7)
    source = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_id,
            effective_from=(today - timedelta(days=28)).isoformat(),
            effective_through=None,
        ),
    )
    assert source.status_code == 201, source.text

    duplicated = request(
        "POST",
        f"/api/v1/schedules/{source.json()['id']}/duplicates",
        {
            "start_date": first_duplicate_date.isoformat(),
            "additional_weeks": 3,
        },
    )
    assert duplicated.status_code == 201, duplicated.text
    result = duplicated.json()
    assert (
        result["source"]["effective_through"]
        == (first_duplicate_date - timedelta(days=1)).isoformat()
    )
    assert [item["subject"] for item in result["duplicates"]] == [
        "Pertemuan 2 - Praktikum Sintetis",
        "Pertemuan 3 - Praktikum Sintetis",
        "Pertemuan 4 - Praktikum Sintetis",
    ]
    assert [item["effective_from"] for item in result["duplicates"]] == [
        first_duplicate_date.isoformat(),
        (first_duplicate_date + timedelta(days=7)).isoformat(),
        (first_duplicate_date + timedelta(days=14)).isoformat(),
    ]
    assert all(
        item["effective_from"] == item["effective_through"]
        and item["weekday"] == result["source"]["weekday"]
        and item["start_time"] == result["source"]["start_time"]
        and item["end_time"] == result["source"]["end_time"]
        for item in result["duplicates"]
    )


def test_duplicate_schedule_preserves_commit_if_response_refresh_fails(
    api_database: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    class_a, _, labs = setup_master_data()
    today = datetime.now(ZoneInfo("Asia/Jakarta")).date()
    first_duplicate_date = upcoming_weekday(1, today) + timedelta(days=7)
    source = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            str(UUID(int=43)),
            effective_from=(today - timedelta(days=28)).isoformat(),
            effective_through=None,
        ),
    )
    assert source.status_code == 201, source.text
    source_id = UUID(source.json()["id"])

    def fail_source_refresh(_session: Session, instance: object) -> None:
        assert isinstance(instance, PracticumSchedule)
        assert instance.id == source_id
        raise RuntimeError("simulated read failure after duplicate commit")

    with monkeypatch.context() as patch:
        patch.setattr(Session, "refresh", fail_source_refresh)
        result = request(
            "POST",
            f"/api/v1/schedules/{source_id}/duplicates",
            {"start_date": first_duplicate_date.isoformat(), "additional_weeks": 2},
            raise_app_exceptions=False,
        )
    assert result.status_code == 500, result.text
    assert "simulated read failure" not in result.text

    with api_database() as session:
        persisted = session.get(PracticumSchedule, source_id)
        assert persisted is not None
        assert persisted.effective_through == first_duplicate_date - timedelta(days=1)
        duplicates = session.scalars(
            select(PracticumSchedule)
            .where(PracticumSchedule.id != source_id)
            .order_by(PracticumSchedule.effective_from)
        ).all()
        assert [
            (row.subject, row.effective_from, row.effective_through)
            for row in duplicates
        ] == [
            (
                "Pertemuan 2 - Praktikum Sintetis",
                first_duplicate_date,
                first_duplicate_date,
            ),
            (
                "Pertemuan 3 - Praktikum Sintetis",
                first_duplicate_date + timedelta(days=7),
                first_duplicate_date + timedelta(days=7),
            ),
        ]


def test_duplicate_schedule_until_date_is_inclusive_and_conflicts_are_atomic(
    api_database: sessionmaker[Session],
) -> None:
    class_a, _, labs = setup_master_data()
    teacher_id = str(UUID(int=43))
    today = datetime.now(ZoneInfo("Asia/Jakarta")).date()
    source_start = today - timedelta(days=28)
    source_end = today - timedelta(days=1)
    first_duplicate_date = upcoming_weekday(1, today)
    source = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_id,
            effective_from=source_start.isoformat(),
            effective_through=source_end.isoformat(),
        ),
    )
    assert source.status_code == 201, source.text
    conflict_date = first_duplicate_date + timedelta(days=7)
    conflicting = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_id,
            effective_from=conflict_date.isoformat(),
            effective_through=conflict_date.isoformat(),
        ),
    )
    assert conflicting.status_code == 201, conflicting.text

    duplicated = request(
        "POST",
        f"/api/v1/schedules/{source.json()['id']}/duplicates",
        {
            "start_date": first_duplicate_date.isoformat(),
            "through_date": (first_duplicate_date + timedelta(days=14)).isoformat(),
        },
    )
    assert duplicated.status_code == 409, duplicated.text
    assert duplicated.json()["error"]["code"] == "schedule_conflict"
    assert conflict_date.isoformat() in duplicated.json()["error"]["message"]
    with api_database() as session:
        schedules = session.scalars(select(PracticumSchedule)).all()
        assert len(schedules) == 2
        stored_source = session.get(PracticumSchedule, UUID(source.json()["id"]))
        assert stored_source is not None
        assert stored_source.effective_through == source_end


def test_schedule_update_rejects_conflict_and_can_deactivate(
    api_database: sessionmaker[Session],
) -> None:
    class_a, class_b, labs = setup_master_data()
    teacher_a = str(UUID(int=43))
    first = request(
        "POST",
        "/api/v1/schedules",
        payload(class_a["id"], labs["a"]["id"], teacher_a),
    ).json()
    second = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_b["id"],
            labs["b"]["id"],
            str(UUID(int=44)),
            start_time="11:00",
            end_time="12:00",
        ),
    ).json()

    conflict = request(
        "PATCH",
        f"/api/v1/schedules/{second['id']}",
        {"start_time": "09:30", "end_time": "10:30", "laboratory_id": labs["a"]["id"]},
    )
    assert conflict.status_code == 409
    deactivated = request(
        "PATCH", f"/api/v1/schedules/{first['id']}", {"is_active": False}
    )
    assert deactivated.status_code == 200
    assert deactivated.json()["is_active"] is False


def test_list_schedules_pagination_stable_on_identical_weekday_start(
    api_database: sessionmaker[Session],
) -> None:
    """Same weekday+start_time rows must page without duplication or loss."""
    class_a, class_b, labs = setup_master_data()
    teacher_a = str(UUID(int=43))
    teacher_b = str(UUID(int=44))
    first = request(
        "POST",
        "/api/v1/schedules",
        payload(class_a["id"], labs["a"]["id"], teacher_a),
    )
    assert first.status_code == 201, first.text
    second = request(
        "POST",
        "/api/v1/schedules",
        {
            **payload(class_b["id"], labs["b"]["id"], teacher_b),
            "subject": "Praktikum Kedua",
        },
    )
    assert second.status_code == 201, second.text
    page_one = request("GET", "/api/v1/schedules?limit=1&offset=0")
    page_two = request("GET", "/api/v1/schedules?limit=1&offset=1")
    assert page_one.status_code == 200
    assert page_two.status_code == 200
    first_id = page_one.json()["items"][0]["id"]
    second_id = page_two.json()["items"][0]["id"]
    assert first_id != second_id
    assert {first_id, second_id} == {first.json()["id"], second.json()["id"]}


def test_list_schedules_filters_by_effective_date_window_and_weekday(
    api_database: sessionmaker[Session],
) -> None:
    class_a, class_b, labs = setup_master_data()
    teacher_a = str(UUID(int=43))
    teacher_b = str(UUID(int=44))
    schedules = [
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_a,
            effective_from="2026-11-17",
            effective_through="2026-11-17",
            weekday=1,
        ),
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_a,
            effective_from="2026-11-10",
            effective_through="2026-11-15",
            weekday=2,
        ),
        payload(
            class_b["id"],
            labs["b"]["id"],
            teacher_b,
            effective_from="2026-10-01",
            effective_through=None,
            weekday=3,
        ),
        payload(
            class_b["id"],
            labs["b"]["id"],
            teacher_b,
            effective_from="2026-11-23",
            effective_through="2026-12-01",
            weekday=4,
        ),
    ]
    created = [request("POST", "/api/v1/schedules", body) for body in schedules]
    assert all(response.status_code == 201 for response in created), [
        response.text for response in created
    ]

    week = request("GET", "/api/v1/schedules?starts_on=2026-11-16&ends_on=2026-11-22")
    assert week.status_code == 200, week.text
    assert week.json()["pagination"]["total"] == 2
    monday = request(
        "GET",
        "/api/v1/schedules?starts_on=2026-11-16&ends_on=2026-11-22&weekday=1",
    )
    assert monday.status_code == 200, monday.text
    assert monday.json()["pagination"]["total"] == 1
    invalid_range = request(
        "GET", "/api/v1/schedules?starts_on=2026-11-23&ends_on=2026-11-22"
    )
    assert invalid_range.status_code == 422


def test_schedule_delete_preserves_history_and_blocks_active_session(
    api_database: sessionmaker[Session],
) -> None:
    class_a, _, labs = setup_master_data()
    teacher_a = str(UUID(int=43))

    unused = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_a,
            effective_from="2026-09-01",
            effective_through="2026-09-01",
        ),
    )
    assert unused.status_code == 201, unused.text
    removed = request("DELETE", f"/api/v1/schedules/{unused.json()['id']}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["action"] == "deleted"

    historical = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_a,
            effective_from="2026-09-02",
            effective_through="2026-09-02",
        ),
    )
    assert historical.status_code == 201, historical.text
    opened_at = datetime.now(UTC)
    with api_database.begin() as session:
        session.add(
            AttendanceSession(
                practicum_schedule_id=UUID(historical.json()["id"]),
                status="closed",
                opened_at=opened_at,
                closed_at=opened_at + timedelta(minutes=30),
            )
        )
    archived = request("DELETE", f"/api/v1/schedules/{historical.json()['id']}")
    assert archived.status_code == 200, archived.text
    assert archived.json()["action"] == "archived"
    with api_database() as session:
        stored = session.get(PracticumSchedule, UUID(historical.json()["id"]))
        assert stored is not None and stored.is_active is False

    active = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            teacher_a,
            effective_from="2026-09-03",
            effective_through="2026-09-03",
        ),
    )
    assert active.status_code == 201, active.text
    with api_database.begin() as session:
        session.add(
            AttendanceSession(
                practicum_schedule_id=UUID(active.json()["id"]),
                status="active",
                opened_at=datetime.now(UTC),
            )
        )
    blocked = request("DELETE", f"/api/v1/schedules/{active.json()['id']}")
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "schedule_has_active_session"


def test_class_delete_archives_schedules_and_prevents_new_sessions(
    api_database: sessionmaker[Session],
) -> None:
    class_a, _, labs = setup_master_data()
    created = request(
        "POST",
        "/api/v1/schedules",
        payload(
            class_a["id"],
            labs["a"]["id"],
            str(UUID(int=43)),
            effective_from="2026-11-21",
            effective_through=None,
        ),
    )
    assert created.status_code == 201, created.text

    archived = request("DELETE", f"/api/v1/classes/{class_a['id']}")
    assert archived.status_code == 200, archived.text
    assert archived.json()["action"] == "archived"
    with api_database() as session:
        stored_schedule = session.get(PracticumSchedule, UUID(created.json()["id"]))
        assert stored_schedule is not None and stored_schedule.is_active is False


def test_delegated_laborant_can_manage_assigned_schedule_without_operating_session(
    api_database: sessionmaker[Session],
) -> None:
    class_a, class_b, labs = setup_master_data()
    teacher_a = str(UUID(int=43))
    teacher_b = str(UUID(int=44))
    start = upcoming_weekday(1) + timedelta(days=7)
    created_account = request(
        "POST",
        "/api/v1/accounts",
        {
            "email": "scheduler@example.test",
            "full_name": "Test delegated scheduler",
            "role": "LABORANT",
            "password": "ScheduleAccount1!",
        },
    )
    assert created_account.status_code == 201, created_account.text
    account = created_account.json()
    for classroom, lab, teacher in (
        (class_a, labs["a"], teacher_a),
        (class_b, labs["b"], teacher_b),
    ):
        assert request(
            "POST",
            "/api/v1/accounts/class-laboratories",
            {"class_id": classroom["id"], "laboratory_id": lab["id"]},
        ).is_success
        assert request(
            "POST",
            f"/api/v1/accounts/{teacher}/teacher-assignments",
            {"class_id": classroom["id"], "starts_on": start.isoformat()},
        ).is_success
    assert request(
        "POST",
        f"/api/v1/accounts/{account['id']}/laborant-assignments",
        {"laboratory_id": labs["a"]["id"]},
    ).is_success
    principal = AuthenticatedUser(
        id=UUID(account["id"]),
        email=account["email"],
        full_name=account["full_name"],
        roles=frozenset({RoleCode.LABORANT}),
        extra_permissions=frozenset(
            {Permission.SCHEDULE_READ, Permission.SCHEDULE_MANAGE}
        ),
    )
    assert Permission.SESSION_OPERATE not in principal.permissions
    app.dependency_overrides[get_current_user] = lambda: principal
    teacher_endpoint = "/api/v1/schedules/teachers"
    assert request("GET", teacher_endpoint).json() == []
    scoped_teacher_endpoint = (
        teacher_endpoint + f"?class_id={class_a['id']}&laboratory_id={labs['a']['id']}"
    )
    candidates = request(
        "GET", scoped_teacher_endpoint + f"&effective_on={start.isoformat()}"
    )
    assert candidates.status_code == 200, candidates.text
    assert [choice["id"] for choice in candidates.json()] == [teacher_a]
    assert (
        request(
            "GET",
            scoped_teacher_endpoint + f"&effective_on={start - timedelta(days=1)}",
        ).json()
        == []
    )

    endpoint = "/api/v1/schedules"
    payload_a = payload(
        class_a["id"],
        labs["a"]["id"],
        teacher_a,
        effective_from=start.isoformat(),
        effective_through=start.isoformat(),
    )
    response = request("POST", endpoint, payload_a)
    assert response.status_code == 201, response.text
    schedule_path = f"{endpoint}/{response.json()['id']}"
    edited = request("PATCH", schedule_path, {"subject": "Jadwal Laboran diedit"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["subject"] == "Jadwal Laboran diedit"
    assert request("POST", endpoint, payload_a).status_code == 409
    duplicate = request(
        "POST",
        schedule_path + "/duplicates",
        {"additional_weeks": 1, "start_date": (start + timedelta(days=7)).isoformat()},
    )
    assert duplicate.status_code == 201, duplicate.text
    assert len(duplicate.json()["duplicates"]) == 1
    assert request("DELETE", schedule_path).is_success


@pytest.mark.parametrize("api_database", ["sqlite", "postgresql"], indirect=True)
def test_calendar_filter_counts_only_actual_schedule_occurrences(
    api_database: sessionmaker[Session],
) -> None:
    class_a, class_b, labs = setup_master_data()
    base = "/api/v1/schedules"
    tuesday = request(
        "POST",
        base,
        payload(
            class_a["id"],
            labs["a"]["id"],
            str(UUID(int=43)),
            weekday=1,
            effective_from="2026-11-16",  # Monday, before first Tuesday occurrence.
            effective_through="2026-11-30",  # Monday, after last Tuesday occurrence.
        ),
    )
    wednesday = request(
        "POST",
        base,
        payload(
            class_b["id"],
            labs["b"]["id"],
            str(UUID(int=44)),
            weekday=2,
            effective_from="2026-11-16",
            effective_through=None,
        ),
    )
    assert tuesday.status_code == 201, tuesday.text
    assert wednesday.status_code == 201, wednesday.text

    today = request("GET", f"{base}?starts_on=2026-11-17&ends_on=2026-11-17&limit=1")
    assert today.status_code == 200, today.text
    assert today.json()["pagination"]["total"] == 1
    assert [item["id"] for item in today.json()["items"]] == [tuesday.json()["id"]]

    other_weekday = request(
        "GET", f"{base}?starts_on=2026-11-17&ends_on=2026-11-17&weekday=2"
    )
    assert other_weekday.json()["pagination"]["total"] == 0
    before_first = request("GET", f"{base}?ends_on=2026-11-16")
    assert before_first.json()["pagination"]["total"] == 0
    after_last = request("GET", f"{base}?starts_on=2026-11-25")
    # Tuesday Nov 24 is before the filter and Dec 1 is after effective_through.
    assert after_last.json()["pagination"]["total"] == 1
    assert [item["id"] for item in after_last.json()["items"]] == [
        wednesday.json()["id"]
    ]

    week = request("GET", f"{base}?starts_on=2026-11-16&ends_on=2026-11-22")
    assert week.json()["pagination"]["total"] == 2
