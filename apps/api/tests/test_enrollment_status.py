from __future__ import annotations

import asyncio
import os
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event
from typing import cast
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.engine.interfaces import DBAPICursor, ExecutionContext
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.db.base import Base
from presensi_api.db.models import (
    ClassLaboratory,
    ClassStudent,
    FaceTemplate,
    LaborantLabAssignment,
    Laboratory,
    SchoolClass,
    Student,
    User,
)
from presensi_api.db.session import get_db_session
from presensi_api.main import app


@pytest.fixture
def enrollment_database(
    request: pytest.FixtureRequest,
) -> Generator[sessionmaker[Session], None, None]:
    namespace_engine = None
    schema = f"staged_enrollment_status_{uuid4().hex}"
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
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=UUID(int=42),
        email="laborant@example.test",
        full_name="Test Laborant",
        roles=frozenset({RoleCode.LABORANT}),
    )
    with factory.begin() as seed:
        seed.add(
            User(
                id=UUID(int=42),
                email="laborant@example.test",
                full_name="Test Laborant",
                password_hash="test-hash",
            )
        )
        seed.add(Laboratory(id=UUID(int=7), code="LAB-T", name="Lab T"))
        seed.flush()
        seed.add(LaborantLabAssignment(user_id=UUID(int=42), laboratory_id=UUID(int=7)))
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
    path: str, *, method: str = "GET", json_body: dict[str, object] | None = None
) -> httpx.Response:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.request(method, path, json=json_body)

    return asyncio.run(send())


@pytest.mark.parametrize("enrollment_database", ["sqlite", "postgresql"], indirect=True)
def test_class_roster_returns_enrollment_status_without_face_payload(
    enrollment_database: sessionmaker[Session],
) -> None:
    with enrollment_database.begin() as session:
        school_class = SchoolClass(
            code="X-A",
            name="Kelas X A",
            grade=10,
            academic_year="2026-2027",
        )
        not_enrolled = Student(student_number="S-001", full_name="Synthetic One")
        enrolled = Student(student_number="S-002", full_name="Synthetic Two")
        needs_reenrollment = Student(
            student_number="S-003", full_name="Synthetic Three"
        )
        session.add_all([school_class, not_enrolled, enrolled, needs_reenrollment])
        session.flush()
        session.add_all(
            [
                ClassStudent(class_id=school_class.id, student_id=student.id)
                for student in (not_enrolled, enrolled, needs_reenrollment)
            ]
        )
        session.add(
            ClassLaboratory(class_id=school_class.id, laboratory_id=UUID(int=7))
        )
        session.add_all(
            [
                FaceTemplate(
                    student_id=enrolled.id,
                    model_name="synthetic-model",
                    model_version="1",
                    embedding_ciphertext=b"synthetic-ciphertext",
                    encryption_key_id="test-v1",
                    embedding_dimension=3,
                    quality_metadata={"capture_count": 4},
                ),
                FaceTemplate(
                    student_id=enrolled.id,
                    model_name="synthetic-older-model",
                    model_version="1",
                    quality_metadata={"capture_count": 4},
                    revoked_at=datetime.now(UTC),
                ),
                FaceTemplate(
                    student_id=needs_reenrollment.id,
                    model_name="synthetic-model",
                    model_version="1",
                    quality_metadata={"capture_count": 4},
                    revoked_at=datetime.now(UTC),
                ),
            ]
        )
        class_id = school_class.id

    response = request(f"/api/v1/enrollments/class-status?class_id={class_id}")

    assert response.status_code == 200
    assert [
        (row["student_number"], row["template_status"]) for row in response.json()
    ] == [
        ("S-001", "not_enrolled"),
        ("S-002", "enrolled"),
        ("S-003", "needs_reenrollment"),
    ]
    assert "embedding_ciphertext" not in response.text
    assert "embedding" not in response.text


def test_class_enrollment_status_returns_not_found_for_unknown_class(
    enrollment_database: sessionmaker[Session],
) -> None:
    response = request(f"/api/v1/enrollments/class-status?class_id={UUID(int=77)}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "class_not_found"


def test_class_status_masked_outside_laborant_scope(
    enrollment_database: sessionmaker[Session],
) -> None:
    with enrollment_database.begin() as session:
        other_class = SchoolClass(
            code="X-B",
            name="Kelas X B",
            grade=10,
            academic_year="2026-2027",
        )
        session.add(other_class)
        session.flush()
        other_id = other_class.id
    # Laboran (lab T) membuka kelas tanpa relasi ke labnya -> disamarkan 404.
    response = request(f"/api/v1/enrollments/class-status?class_id={other_id}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "class_not_found"


def test_class_status_allowed_for_admin(
    enrollment_database: sessionmaker[Session],
) -> None:
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=UUID(int=1),
        email="admin@example.test",
        full_name="Test Admin",
        roles=frozenset({RoleCode.ADMIN}),
    )
    try:
        with enrollment_database.begin() as session:
            school_class = SchoolClass(
                code="X-C",
                name="Kelas X C",
                grade=10,
                academic_year="2026-2027",
            )
            session.add(school_class)
            session.flush()
            class_id = school_class.id
        response = request(f"/api/v1/enrollments/class-status?class_id={class_id}")
        assert response.status_code == 200
    finally:
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            id=UUID(int=42),
            email="laborant@example.test",
            full_name="Test Laborant",
            roles=frozenset({RoleCode.LABORANT}),
        )


@pytest.mark.parametrize("enrollment_database", ["postgresql"], indirect=True)
def test_class_enrollment_status_uses_same_snapshot_during_deactivation(
    enrollment_database: sessionmaker[Session],
) -> None:
    admin_id = UUID(int=1)
    with enrollment_database.begin() as db:
        db.add(
            User(
                id=admin_id,
                email="admin@example.test",
                full_name="Synthetic Admin",
                password_hash="test-hash",
            )
        )
        school_class = SchoolClass(
            code="X-SNAPSHOT",
            name="Snapshot Class",
            grade=10,
            academic_year="2026-2027",
        )
        student = Student(student_number="S-001", full_name="Synthetic")
        db.add_all([school_class, student])
        db.flush()
        class_id, student_id = school_class.id, student.id
        db.add_all(
            [
                ClassStudent(class_id=class_id, student_id=student_id),
                ClassLaboratory(class_id=class_id, laboratory_id=UUID(int=7)),
                FaceTemplate(
                    student_id=student_id,
                    model_name="synthetic-model",
                    model_version="1",
                    embedding_ciphertext=b"synthetic-ciphertext",
                    encryption_key_id="test-v1",
                    embedding_dimension=3,
                ),
            ]
        )
    original_principal = app.dependency_overrides[get_current_user]
    engine = cast(Engine, enrollment_database.kw["bind"])
    roster_read = Event()
    release_read = Event()
    path = f"/api/v1/enrollments/class-status?class_id={class_id}"
    student_path = f"/api/v1/students/{student_id}"

    def hold_roster_result(
        _connection: Connection,
        _cursor: DBAPICursor,
        statement: str,
        _parameters: object,
        _context: ExecutionContext | None,
        _executemany: bool,
    ) -> None:
        if "FROM students JOIN class_students" in statement:
            roster_read.set()
            assert release_read.wait(10)

    event.listen(engine, "after_cursor_execute", hold_roster_result)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(request, path)
            try:
                assert roster_read.wait(5), "enrollment roster query did not execute"
                # The enrollment operator has already started the read.
                app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
                    id=admin_id,
                    email="admin@example.test",
                    full_name="Synthetic Admin",
                    roles=frozenset({RoleCode.ADMIN}),
                )
                disabled = request(
                    student_path,
                    method="PATCH",
                    json_body={"is_active": False},
                )
                assert disabled.status_code == 200, disabled.text
            finally:
                release_read.set()
            snapshot = pending.result(timeout=5)
    finally:
        app.dependency_overrides[get_current_user] = original_principal
        event.remove(engine, "after_cursor_execute", hold_roster_result)

    assert snapshot.status_code == 200, snapshot.text
    assert [(row["id"], row["template_status"]) for row in snapshot.json()] == [
        (str(student_id), "enrolled")
    ]
    fresh = request(path)
    assert fresh.status_code == 200, fresh.text
    assert fresh.json() == []
