from __future__ import annotations

import asyncio
import base64
import json
import os
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from threading import Barrier
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import create_engine, delete, event, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema

from presensi_api import enrollment_review
from presensi_api.api.errors import ApiProblem
from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.request_rate_limit import SlidingWindowRateLimiter
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.api.security.scope import ensure_student_read
from presensi_api.api.v1.routers import enrollment_templates
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AuditLog,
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
from presensi_api.enrollment_processing import (
    EnrollmentFrameResult,
    get_enrollment_processor,
)
from presensi_api.main import app
from presensi_api.runtime_configuration import enrollment_quality_from_environment

OPERATOR_ID = UUID("c8939f05-b76a-4f6f-bf5c-7e0f326c56c1")
TARGET_STUDENT_ID = UUID("994548ad-b426-4b6c-9e9b-28251268ac20")
DUPLICATE_STUDENT_ID = UUID("e4a9424d-8b9b-41dc-8e8b-d821649788a6")
CLASS_ID = UUID("d8246302-3c60-4517-b5ae-e76f69b0e641")
CAPTURE_PATH = "/api/v1/enrollments/captures"
UploadFixture = list[tuple[str, tuple[str, bytes, str]]]


class SyntheticEnrollmentProcessor:
    def __init__(self, *, reject_last: bool = False, accept_count: int = 10) -> None:
        self.reject_last = reject_last
        self.accept_count = accept_count
        self.calls = 0
        self.model_version = "synthetic-v1"

    def process(
        self, image_bytes: bytes, *, model_version: str
    ) -> EnrollmentFrameResult:
        del model_version
        self.calls += 1
        capture_number = image_bytes[0]
        accepted = capture_number < self.accept_count and not (
            self.reject_last and capture_number == 4
        )
        score = 0.7 + capture_number / 10
        return EnrollmentFrameResult(
            accepted=accepted,
            model_name="synthetic-sface",
            model_version=self.model_version,
            embedding=(1.0, 0.0, 0.0) if accepted else None,
            quality_score=score if accepted else 0.0,
            quality_metadata={"score": score, "accepted": accepted},
            reason=None if accepted else "quality_rejected",
        )


@pytest.fixture
def enrollment_db_url(request: pytest.FixtureRequest) -> str | None:
    if not getattr(request, "param", False):
        return None
    url = os.getenv("PRESENSI_TEST_ENROLLMENT_POSTGRES_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL test URL was not configured")
    return url


@pytest.fixture
def enrollment_runtime(
    monkeypatch: pytest.MonkeyPatch,
    enrollment_db_url: str | None,
) -> Generator[tuple[sessionmaker[Session], SyntheticEnrollmentProcessor], None, None]:
    monkeypatch.setenv(
        "PRESENSI_FACE_TEMPLATE_KEYS",
        json.dumps({"test-v1": base64.b64encode(b"t" * 32).decode("ascii")}),
    )
    monkeypatch.setenv("PRESENSI_FACE_TEMPLATE_ACTIVE_KEY_ID", "test-v1")
    monkeypatch.setenv("JWT_SECRET", "test-enrollment-secret-never-use-in-production")
    monkeypatch.setenv("PRESENSI_ENROLLMENT_DUPLICATE_WARNING_THRESHOLD", "0.9")
    namespace_engine = None
    schema = f"staged_enrollment_{uuid4().hex}"
    if enrollment_db_url is None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
    else:
        namespace_engine = create_engine(enrollment_db_url)
        with namespace_engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        engine = create_engine(
            enrollment_db_url,
            connect_args={"options": f"-csearch_path={schema}"},
        )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    processor = SyntheticEnrollmentProcessor(reject_last=True)
    app.dependency_overrides[get_db_session] = override_db
    app.state.request_rate_limiter = SlidingWindowRateLimiter()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=OPERATOR_ID,
        email="laborant@example.test",
        full_name="Synthetic Laborant",
        roles=frozenset({RoleCode.LABORANT}),
    )
    app.dependency_overrides[get_enrollment_processor] = lambda: processor
    with factory.begin() as session:
        school_class = SchoolClass(
            id=CLASS_ID,
            code="X-SYNTH",
            name="Synthetic Class",
            grade=10,
            academic_year="2026-2027",
        )
        student = Student(
            id=TARGET_STUDENT_ID,
            student_number="S-001",
            full_name="Synthetic Target",
        )
        session.add_all(
            [
                school_class,
                User(
                    id=OPERATOR_ID,
                    email="laborant@example.test",
                    full_name="Synthetic Laborant",
                    password_hash="unused-test-hash",
                ),
                student,
                Student(
                    id=DUPLICATE_STUDENT_ID,
                    student_number="S-002",
                    full_name="Synthetic Lookalike",
                ),
            ]
        )
        session.flush()
        lab_id = UUID("11111111-1111-1111-1111-111111111111")
        session.add(Laboratory(id=lab_id, code="LAB-SYN", name="Synthetic Lab"))
        session.flush()
        session.add(LaborantLabAssignment(user_id=OPERATOR_ID, laboratory_id=lab_id))
        session.add(ClassStudent(class_id=CLASS_ID, student_id=TARGET_STUDENT_ID))
        session.add(ClassStudent(class_id=CLASS_ID, student_id=DUPLICATE_STUDENT_ID))
        session.add(ClassLaboratory(class_id=CLASS_ID, laboratory_id=lab_id))
    try:
        yield factory, processor
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        if namespace_engine is not None:
            with namespace_engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
            namespace_engine.dispose()


def _request(
    method: str,
    path: str,
    *,
    data: dict[str, str] | None = None,
    body: dict[str, str] | None = None,
    files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
) -> httpx.Response:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.request(method, path, data=data, files=files, json=body)

    return asyncio.run(send())


def _captures(count: int = 5) -> list[tuple[str, tuple[str, bytes, str]]]:
    return [
        (
            "captures",
            (
                f"capture-{index}.jpg",
                bytes([index]) + b"-synthetic-private-frame",
                "image/jpeg",
            ),
        )
        for index in range(count)
    ]


def _review(
    files: UploadFixture, student_id: UUID = TARGET_STUDENT_ID
) -> httpx.Response:
    return _request(
        "POST",
        f"{CAPTURE_PATH}/review",
        data={"student_id": str(student_id)},
        files=files,
    )


def _confirm(
    token: str,
    files: UploadFixture,
    *,
    student_id: UUID = TARGET_STUDENT_ID,
    confirmed: str = "true",
    path: str = f"{CAPTURE_PATH}/confirm",
) -> httpx.Response:
    return _request(
        "POST",
        path,
        data={
            "student_id": str(student_id),
            "review_token": token,
            "confirmed": confirmed,
        },
        files=files,
    )


def _review_then_confirm(files: UploadFixture) -> httpx.Response:
    preview = _review(files)
    assert preview.status_code == 200, preview.text
    return _confirm(preview.json()["review_token"], files)


def _assert_nothing_persisted(factory: sessionmaker[Session]) -> None:
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(FaceTemplate)) == 0
        assert session.scalar(select(func.count()).select_from(AuditLog)) == 0


def test_byte_identical_captures_cannot_supply_three_distinct_frames(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, processor = enrollment_runtime
    first, second = _captures(2)
    repeated = ("captures", ("different-filename.jpg", first[1][1], "image/jpeg"))
    response = _review([first, repeated, second])
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "insufficient_distinct_captures"
    assert response.json()["error"]["details"][0]["code"] == "duplicate_capture"
    assert response.json()["error"]["details"][0]["field"] == "Foto 2"
    assert processor.calls == 0
    _assert_nothing_persisted(factory)


def test_duplicate_capture_is_not_embedded_or_used_twice_when_batch_has_three_unique(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, processor = enrollment_runtime
    first, second, third = _captures(3)
    files = [first, second, first, third]
    preview = _review(files)
    assert preview.status_code == 200
    body = preview.json()
    assert (body["accepted_frames"], body["rejected_frames"]) == (3, 1)
    assert body["frame_issues"][0]["code"] == "duplicate_capture"
    assert body["frame_issues"][0]["field"] == "Foto 3"
    assert processor.calls == 3
    _assert_nothing_persisted(factory)
    result = _confirm(body["review_token"], files)
    assert result.status_code == 201
    assert result.json()["template_count"] == 3
    assert processor.calls == 6


def test_abandoned_review_and_legacy_payload_do_not_enroll(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, processor = enrollment_runtime
    preview = _review(_captures())
    assert preview.status_code == 200
    assert preview.headers["Cache-Control"] == "private, no-store"
    body = preview.json()
    assert datetime.fromisoformat(body["expires_at"]).tzinfo is not None
    assert "enrollment_batch_id" not in body and "template_status" not in body
    assert body["duplicate_warnings"] == []
    _assert_nothing_persisted(factory)

    for path in (CAPTURE_PATH, f"{CAPTURE_PATH}/confirm"):
        unreviewed = _request(
            "POST",
            path,
            data={"student_id": str(TARGET_STUDENT_ID)},
            files=_captures(),
        )
        assert unreviewed.status_code == 422
        assert unreviewed.json()["error"]["code"] == "enrollment_confirmation_required"
    rejected = _confirm(body["review_token"], _captures(), confirmed="false")
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "enrollment_confirmation_required"
    assert processor.calls == len(_captures())
    _assert_nothing_persisted(factory)


def test_confirmation_is_stable_and_no_old_receipt_recreates_revoked_batch(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, processor = enrollment_runtime
    fixture = _captures()
    preview = _review(fixture)
    token = preview.json()["review_token"]
    first = _confirm(token, fixture)
    second = _confirm(token, fixture, path=CAPTURE_PATH)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    body = first.json()
    assert body["confirmation_required"] is False
    assert processor.calls == 2 * len(fixture)
    with factory() as session:
        templates = session.scalars(select(FaceTemplate)).all()
        assert len(templates) == body["template_count"] == 4
        assert {str(row.enrollment_batch_id) for row in templates} == {
            body["enrollment_batch_id"],
        }
        template_id = templates[0].id
        audit = session.scalars(select(AuditLog)).one()
        assert str(audit.id) == body["enrollment_batch_id"]
        assert audit.after_state is not None
        assert audit.after_state["explicitly_confirmed"] is True
        assert token not in json.dumps(audit.after_state)

    revoked = _request("POST", f"/api/v1/face-templates/{template_id}/revoke")
    assert revoked.status_code == 200
    retry = _confirm(token, fixture)
    assert retry.status_code == 409
    assert retry.json()["error"]["code"] == "enrollment_review_changed"
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(FaceTemplate)) == 4
        assert (
            session.scalar(
                select(func.count())
                .select_from(FaceTemplate)
                .where(
                    FaceTemplate.revoked_at.is_(None),
                )
            )
            == 0
        )


def test_failed_enrollment_commit_rolls_back_templates_and_audit(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, _processor = enrollment_runtime
    files = _captures()
    preview = _review(files)
    assert preview.status_code == 200
    fixed_template_id = uuid4()
    with monkeypatch.context() as scoped_patch:
        # Force a database constraint conflict inside the template transaction.
        # The review receipt uses a separate UUID source and remains valid.
        scoped_patch.setattr(enrollment_templates, "uuid4", lambda: fixed_template_id)
        failed = _confirm(preview.json()["review_token"], files)
    assert failed.status_code == 409
    assert failed.json()["error"]["code"] == "enrollment_conflict"
    _assert_nothing_persisted(factory)
    assert _confirm(preview.json()["review_token"], files).status_code == 201


@pytest.mark.parametrize(
    "enrollment_db_url", [False, True], ids=["sqlite", "postgresql"], indirect=True
)
def test_lost_database_commit_acknowledgment_is_retryable_without_duplicate_write(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, _processor = enrollment_runtime
    files = _captures()
    preview = _review(files)
    assert preview.status_code == 200
    token = preview.json()["review_token"]
    real_commit = Session.commit

    def commit_then_lose_acknowledgment(session: Session) -> None:
        real_commit(session)
        raise OperationalError(
            None,
            None,
            RuntimeError("synthetic connection diagnostic"),
            connection_invalidated=True,
        )

    with monkeypatch.context() as scoped_patch:
        scoped_patch.setattr(Session, "commit", commit_then_lose_acknowledgment)
        failed = _confirm(token, files)

    assert failed.status_code == 503
    assert failed.json()["error"]["code"] == "enrollment_commit_unconfirmed"
    assert "synthetic connection diagnostic" not in failed.text
    with factory() as session:
        audit = session.scalars(select(AuditLog)).one()
        saved_batch = audit.id
        assert session.scalar(select(func.count()).select_from(FaceTemplate)) == 4

    replay = _confirm(token, files)
    assert replay.status_code == 201
    assert replay.json()["enrollment_batch_id"] == str(saved_batch)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(FaceTemplate)) == 4
        assert session.scalar(select(func.count()).select_from(AuditLog)) == 1


@pytest.mark.parametrize(
    "enrollment_db_url",
    [pytest.param(True, id="postgresql")],
    indirect=True,
)
@pytest.mark.parametrize(
    "same_student", [True, False], ids=["same-receipt", "two-students"]
)
def test_postgresql_concurrent_confirmations_are_consistent(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    same_student: bool,
) -> None:
    factory, _processor = enrollment_runtime
    files = _captures()
    targets = [
        TARGET_STUDENT_ID,
        TARGET_STUDENT_ID if same_student else DUPLICATE_STUDENT_ID,
    ]
    first = _review(files, targets[0])
    assert first.status_code == 200, first.text
    second = first if same_student else _review(files, targets[1])
    assert second.status_code == 200, second.text
    assert (
        first.json()["duplicate_warnings"] == second.json()["duplicate_warnings"] == []
    )
    tokens = [item.json()["review_token"] for item in (first, second)]
    ready = Barrier(2)

    def confirm(index: int) -> httpx.Response:
        ready.wait(timeout=10)
        return _confirm(tokens[index], files, student_id=targets[index])

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(confirm, i) for i in range(2)]
        results = [future.result(20) for future in futures]
    if same_student:
        assert [item.status_code for item in results] == [201, 201]
        assert results[0].json() == results[1].json()
    else:
        assert sorted(item.status_code for item in results) == [201, 409]
        denied = next(item for item in results if item.status_code == 409)
        assert denied.json()["error"]["code"] == "enrollment_review_changed"
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(FaceTemplate)) == 4
        assert session.scalar(select(func.count()).select_from(AuditLog)) == 1


def test_review_receipt_is_bound_to_actor_student_and_original_captures(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, processor = enrollment_runtime
    fixture = _captures()
    preview = _review(fixture)
    receipt = preview.json()["review_token"]
    modified = list(fixture)
    modified[0] = ("captures", ("change.jpg", b"changed-synthetic-frame", "image/jpeg"))
    altered_token = receipt[:-1] + ("a" if receipt[-1] != "a" else "b")
    for reject in (
        _confirm(receipt, modified),
        _confirm(receipt, list(reversed(fixture))),
        _confirm(receipt, fixture, student_id=DUPLICATE_STUDENT_ID),
        _confirm(altered_token, fixture),
    ):
        assert reject.status_code == 409
        assert reject.json()["error"]["code"] == "enrollment_review_invalid"

    # ADMIN can normally access the target, but cannot use a different actor's receipt.
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=uuid4(),
        email="other@example.test",
        full_name="Synthetic Other Operator",
        roles=frozenset({RoleCode.ADMIN}),
    )
    other_operator = _confirm(receipt, fixture)
    assert other_operator.status_code == 409
    assert other_operator.json()["error"]["code"] == "enrollment_review_invalid"
    assert processor.calls == len(fixture)
    _assert_nothing_persisted(factory)


def test_review_scope_is_rechecked_when_confirming(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, _processor = enrollment_runtime
    preview = _review(_captures())
    assert preview.status_code == 200
    with factory.begin() as session:
        session.execute(delete(LaborantLabAssignment))
    denied = _confirm(preview.json()["review_token"], _captures())
    assert denied.status_code == 404
    assert denied.json()["error"]["code"] == "student_not_found"
    _assert_nothing_persisted(factory)


@pytest.mark.parametrize("change", ["expired", "model", "quality", "lookalike"])
def test_confirmation_rejects_stale_review_facts(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    factory, processor = enrollment_runtime
    monkeypatch.setattr(enrollment_review, "_current_second", lambda: 1_700_000_000)
    preview = _review(_captures())
    assert preview.status_code == 200
    token = preview.json()["review_token"]
    if change == "expired":
        monkeypatch.setattr(
            enrollment_review,
            "_current_second",
            lambda: 1_700_000_000 + enrollment_review.REVIEW_TTL_SECONDS,
        )
    elif change == "model":
        processor.model_version = "synthetic-v2"
    elif change == "quality":
        processor.accept_count = (
            3  # Still sufficient, but no longer the reviewed result.
        )
    else:
        from presensi_api.biometric_crypto import FaceTemplateKeyring

        template_id = uuid4()
        encrypted = FaceTemplateKeyring.from_environment().encrypt(
            (1.0, 0.0, 0.0),
            template_id=template_id,
            student_id=DUPLICATE_STUDENT_ID,
            model_name="synthetic-sface",
            model_version="synthetic-v1",
        )
        with factory.begin() as session:
            session.add(
                FaceTemplate(
                    id=template_id,
                    student_id=DUPLICATE_STUDENT_ID,
                    enrollment_batch_id=uuid4(),
                    model_name="synthetic-sface",
                    model_version="synthetic-v1",
                    embedding_ciphertext=encrypted.ciphertext,
                    encryption_key_id=encrypted.key_id,
                    embedding_dimension=encrypted.dimension,
                    quality_metadata={},
                )
            )
    result = _confirm(token, _captures())
    assert result.status_code == 409
    expected = "expired" if change == "expired" else "changed"
    assert result.json()["error"]["code"] == f"enrollment_review_{expected}"
    with factory() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(FaceTemplate)
                .where(
                    FaceTemplate.student_id == TARGET_STUDENT_ID,
                )
            )
            == 0
        )
        assert session.scalar(select(func.count()).select_from(AuditLog)) == 0


@pytest.mark.parametrize(
    "lookalike_in_scope", [True, False], ids=["own-lab", "other-lab"]
)
def test_capture_enrollment_warns_without_revealing_another_student(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    caplog: pytest.LogCaptureFixture,
    lookalike_in_scope: bool,
) -> None:
    factory, processor = enrollment_runtime
    from presensi_api.biometric_crypto import FaceTemplateKeyring

    keyring = FaceTemplateKeyring.from_environment()
    existing_id = uuid4()
    existing_batch = uuid4()
    encrypted = keyring.encrypt(
        (1.0, 0.0, 0.0),
        template_id=existing_id,
        student_id=DUPLICATE_STUDENT_ID,
        model_name="synthetic-sface",
        model_version="synthetic-v1",
    )
    with factory.begin() as session:
        if not lookalike_in_scope:
            outside_class_id = uuid4()
            outside_lab_id = uuid4()
            session.add_all(
                [
                    SchoolClass(
                        id=outside_class_id,
                        code="X-OUTSIDE",
                        name="Synthetic Other Class",
                        grade=10,
                        academic_year="2026-2027",
                    ),
                    Laboratory(
                        id=outside_lab_id,
                        code="LAB-OUTSIDE",
                        name="Synthetic Other Lab",
                    ),
                ]
            )
            session.flush()
            session.execute(
                delete(ClassStudent).where(
                    ClassStudent.student_id == DUPLICATE_STUDENT_ID
                )
            )
            session.add(
                ClassStudent(class_id=outside_class_id, student_id=DUPLICATE_STUDENT_ID)
            )
            session.add(
                ClassLaboratory(class_id=outside_class_id, laboratory_id=outside_lab_id)
            )
            session.flush()

        operator = AuthenticatedUser(
            id=OPERATOR_ID,
            email="laborant@example.test",
            full_name="Synthetic Laborant",
            roles=frozenset({RoleCode.LABORANT}),
        )
        ensure_student_read(session, operator, TARGET_STUDENT_ID)
        if lookalike_in_scope:
            ensure_student_read(session, operator, DUPLICATE_STUDENT_ID)
        else:
            with pytest.raises(ApiProblem):
                ensure_student_read(session, operator, DUPLICATE_STUDENT_ID)

        session.add(
            FaceTemplate(
                id=existing_id,
                student_id=DUPLICATE_STUDENT_ID,
                enrollment_batch_id=existing_batch,
                model_name="synthetic-sface",
                model_version="synthetic-v1",
                embedding_ciphertext=encrypted.ciphertext,
                encryption_key_id=encrypted.key_id,
                embedding_dimension=encrypted.dimension,
                quality_metadata={"score": 0.9},
            )
        )

    review = _request(
        "POST",
        f"{CAPTURE_PATH}/review",
        data={"student_id": str(TARGET_STUDENT_ID)},
        files=_captures(),
    )
    assert review.status_code == 200, review.text
    assert review.headers["Cache-Control"] == "private, no-store"
    assert review.json()["duplicate_warnings"] == [{"code": "potential_duplicate"}]
    assert "enrollment_batch_id" not in review.json()
    assert str(DUPLICATE_STUDENT_ID) not in review.text
    assert "S-002" not in review.text
    assert "Synthetic Lookalike" not in review.text
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(FaceTemplate)) == 1
        assert session.scalar(select(func.count()).select_from(AuditLog)) == 0
    response = _confirm(review.json()["review_token"], _captures())

    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["accepted_frames"] == 4
    assert payload["rejected_frames"] == 1
    assert payload["template_count"] == 4
    assert payload["duplicate_warnings"] == [{"code": "potential_duplicate"}]
    assert payload["confirmation_required"] is False
    assert str(DUPLICATE_STUDENT_ID) not in response.text
    assert "S-002" not in response.text
    assert "Synthetic Lookalike" not in response.text
    assert "similarity" not in response.text
    assert "embedding" not in response.text
    assert "ciphertext" not in response.text
    assert "synthetic-private-frame" not in caplog.text
    assert processor.calls == 10
    with factory() as session:
        templates = session.scalars(
            select(FaceTemplate).where(
                FaceTemplate.student_id == TARGET_STUDENT_ID,
                FaceTemplate.revoked_at.is_(None),
            )
        ).all()
        assert len(templates) == 4
        assert all(
            row.embedding_ciphertext is not None
            and b"-synthetic-private-frame" not in row.embedding_ciphertext
            for row in templates
        )
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "face_template.enrolled")
        )
        assert audit is not None
        assert audit.after_state is not None
        assert audit.after_state["duplicate_warning_count"] == 1
        audit_json = json.dumps(audit.after_state)
        assert str(DUPLICATE_STUDENT_ID) not in audit_json
        assert "Synthetic Lookalike" not in audit_json
        assert "embedding" not in audit_json
        assert "ciphertext" not in audit_json


def test_revoke_enrollment_batch_allows_reenrollment(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, _processor = enrollment_runtime
    created = _review_then_confirm(_captures(4))
    assert created.status_code == 201
    assert created.json()["duplicate_warnings"] == []
    template_page = _request(
        "GET", f"/api/v1/face-templates?student_id={TARGET_STUDENT_ID}"
    )
    assert template_page.status_code == 200
    template_id = template_page.json()["items"][0]["id"]

    revoked = _request("POST", f"/api/v1/face-templates/{template_id}/revoke")

    assert revoked.status_code == 200
    assert revoked.json()["revoked_templates"] == 4
    with factory() as session:
        revoked_templates = session.scalars(
            select(FaceTemplate).where(
                FaceTemplate.student_id == TARGET_STUDENT_ID,
                FaceTemplate.revoked_at.is_not(None),
            )
        ).all()
        assert len(revoked_templates) == 4
        assert all(
            template.embedding_ciphertext is None for template in revoked_templates
        )
        assert all(template.encryption_key_id is None for template in revoked_templates)
        revoke_audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "face_template.revoked")
        )
        assert revoke_audit is not None
    class_status = _request(
        "GET", f"/api/v1/enrollments/class-status?class_id={CLASS_ID}"
    )
    assert class_status.status_code == 200
    assert class_status.json()[0]["template_status"] == "needs_reenrollment"
    re_enrolled = _review_then_confirm(_captures(4))
    assert re_enrolled.status_code == 201
    assert re_enrolled.json()["template_count"] == 4
    with factory() as session:
        active = session.scalars(
            select(FaceTemplate).where(
                FaceTemplate.student_id == TARGET_STUDENT_ID,
                FaceTemplate.revoked_at.is_(None),
            )
        ).all()
        assert len(active) == 4


def test_template_metadata_selects_only_response_fields(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, _processor = enrollment_runtime
    batch_id = uuid4()
    timestamp = datetime(2026, 11, 30, tzinfo=UTC)
    ids = sorted(uuid4() for _ in range(3))
    with factory.begin() as session:
        for index, template_id in enumerate(ids):
            session.add(
                FaceTemplate(
                    id=template_id,
                    student_id=TARGET_STUDENT_ID,
                    enrollment_batch_id=batch_id,
                    model_name="synthetic-metadata",
                    model_version="fixture",
                    created_at=timestamp,
                    revoked_at=timestamp if index == 1 else None,
                    quality_metadata={"score": 0.9, "nested": {"skip": True}},
                    embedding_ciphertext=b"placeholder",
                    encryption_key_id="fixture-key",
                    embedding_dimension=1,
                )
            )

    statements: list[str] = []

    def capture_sql(
        _conn: object, _cursor: object, statement: str, *_args: object
    ) -> None:
        if "FROM face_templates" in statement and "ORDER BY" in statement:
            statements.append(statement)

    engine = factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        path = f"/api/v1/face-templates?student_id={TARGET_STUDENT_ID}&limit=1&offset=1"
        active = _request("GET", path)
        all_templates = _request("GET", path + "&include_revoked=true")
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)

    for response, index, total in ((active, 2, 2), (all_templates, 1, 3)):
        assert response.status_code == 200, response.text
        assert response.json() == {
            "items": [
                {
                    "id": str(ids[index]),
                    "student_id": str(TARGET_STUDENT_ID),
                    "enrollment_batch_id": str(batch_id),
                    "model_name": "synthetic-metadata",
                    "model_version": "fixture",
                    "created_at": "2026-11-30T00:00:00Z",
                    "revoked_at": "2026-11-30T00:00:00Z" if index == 1 else None,
                    "quality_metadata": {"score": 0.9},
                }
            ],
            "pagination": {"limit": 1, "offset": 1, "total": total},
        }
    assert len(statements) == 2
    for statement in statements:
        projection = statement.split("FROM face_templates", 1)[0]
        for field in (
            "embedding_ciphertext",
            "encryption_key_id",
            "embedding_dimension",
        ):
            assert field not in projection


def test_template_metadata_route_is_rate_limited_per_operator(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app.state, "enrollment_reads_per_minute", 1)

    first = _request("GET", "/api/v1/face-templates")
    second = _request("GET", "/api/v1/face-templates")

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "enrollment_rate_limit_exceeded"
    assert 1 <= int(second.headers["Retry-After"]) <= 60
    assert _review_then_confirm(_captures()).status_code == 201


def test_write_limit_does_not_block_roster_or_template_status(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app.state, "enrollment_requests_per_minute", 1)
    files = _captures()
    token = _review(files).json()["review_token"]
    assert _confirm(token, files).status_code == 429
    for _ in range(12):
        assert (
            _request(
                "GET", f"/api/v1/enrollments/class-status?class_id={CLASS_ID}"
            ).status_code
            == 200
        )
        assert _request("GET", "/api/v1/face-templates").status_code == 200
    _assert_nothing_persisted(enrollment_runtime[0])


def test_active_template_keys_can_be_rotated_in_batches(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, _processor = enrollment_runtime
    created = _review_then_confirm(_captures(4))
    assert created.status_code == 201

    monkeypatch.setenv(
        "PRESENSI_FACE_TEMPLATE_KEYS",
        json.dumps(
            {
                "test-v1": base64.b64encode(b"t" * 32).decode("ascii"),
                "test-v2": base64.b64encode(b"n" * 32).decode("ascii"),
            }
        ),
    )
    monkeypatch.setenv("PRESENSI_FACE_TEMPLATE_ACTIVE_KEY_ID", "test-v2")
    from presensi_api import biometric_key_rotation

    monkeypatch.setattr(biometric_key_rotation, "get_session_factory", lambda: factory)
    assert biometric_key_rotation.rotate_active_template_keys(batch_size=2) == 4

    from presensi_api.biometric_crypto import FaceTemplateKeyring

    keyring = FaceTemplateKeyring.from_environment()
    with factory() as session:
        active = session.scalars(
            select(FaceTemplate).where(
                FaceTemplate.student_id == TARGET_STUDENT_ID,
                FaceTemplate.revoked_at.is_(None),
            )
        ).all()
        assert len(active) == 4
        assert all(item.encryption_key_id == "test-v2" for item in active)
        assert all(
            keyring.decrypt(
                item.embedding_ciphertext or b"",
                dimension=item.embedding_dimension or 0,
                key_id=item.encryption_key_id or "",
                template_id=item.id,
                student_id=item.student_id,
                model_name=item.model_name,
                model_version=item.model_version,
            )
            == pytest.approx((1.0, 0.0, 0.0))
            for item in active
        )


def test_low_quality_frames_and_incompatible_uploads_store_nothing(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, processor = enrollment_runtime
    processor.accept_count = 2
    insufficient = _request(
        "POST",
        f"{CAPTURE_PATH}/review",
        data={"student_id": str(TARGET_STUDENT_ID)},
        files=_captures(4),
    )
    assert insufficient.status_code == 422
    assert insufficient.json()["error"]["code"] == "insufficient_quality_captures"
    details = insufficient.json()["error"]["details"]
    assert details
    assert all(item["field"].startswith("Foto ") for item in details)
    assert all(item["code"] == "quality_rejected" for item in details)

    oversized = _request(
        "POST",
        f"{CAPTURE_PATH}/review",
        data={"student_id": str(TARGET_STUDENT_ID)},
        files=[
            (
                "captures",
                ("large.jpg", b"x" * (3 * 1024 * 1024 + 1), "image/jpeg"),
            ),
            *(_captures(2)),
        ],
    )
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "capture_too_large"

    unsupported = _request(
        "POST",
        f"{CAPTURE_PATH}/review",
        data={"student_id": str(TARGET_STUDENT_ID)},
        files=[("captures", ("capture.gif", b"fixture", "image/gif"))] * 3,
    )
    assert unsupported.status_code == 415
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(FaceTemplate)) == 0


def test_capture_content_type_with_charset_suffix_is_accepted(
    enrollment_runtime: tuple["sessionmaker[Session]", "SyntheticEnrollmentProcessor"],
) -> None:
    factory, _processor = enrollment_runtime
    files = [
        (
            "captures",
            (
                f"capture-{index}.jpg",
                bytes([index]) + b"-synthetic-private-frame",
                "image/jpeg; charset=binary",
            ),
        )
        for index in range(3)
    ]
    response = _request(
        "POST",
        f"{CAPTURE_PATH}/review",
        data={"student_id": str(TARGET_STUDENT_ID)},
        files=files,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["accepted_frames"] == 3


def test_enrollment_quality_gates_honor_environment_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enrollment quality env vars must actually move the API gates.

    These four vars were forwarded nowhere (compose/examples), so operators
    tuned invisible code defaults. Defaults mirror the documented examples.
    """
    for name in (
        "PRESENSI_ENROLLMENT_MIN_FACE_PIXELS",
        "PRESENSI_ENROLLMENT_MIN_SHARPNESS",
        "PRESENSI_ENROLLMENT_MIN_BRIGHTNESS",
        "PRESENSI_ENROLLMENT_MAX_BRIGHTNESS",
    ):
        monkeypatch.delenv(name, raising=False)
    assert enrollment_quality_from_environment() == {
        "min_face_pixels": 80,
        "min_sharpness": 45.0,
        "min_brightness": 25.0,
        "max_brightness": 235.0,
    }
    monkeypatch.setenv("PRESENSI_ENROLLMENT_MIN_FACE_PIXELS", "100")
    monkeypatch.setenv("PRESENSI_ENROLLMENT_MIN_SHARPNESS", "50.0")
    monkeypatch.setenv("PRESENSI_ENROLLMENT_MIN_BRIGHTNESS", "30.0")
    monkeypatch.setenv("PRESENSI_ENROLLMENT_MAX_BRIGHTNESS", "220.0")
    assert enrollment_quality_from_environment() == {
        "min_face_pixels": 100,
        "min_sharpness": 50.0,
        "min_brightness": 30.0,
        "max_brightness": 220.0,
    }


def test_revoke_reason_is_validated_and_saved_only_in_audit(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, _processor = enrollment_runtime
    batch = uuid4()
    with factory.begin() as session:
        for _ in range(2):
            session.add(
                FaceTemplate(
                    student_id=TARGET_STUDENT_ID,
                    enrollment_batch_id=batch,
                    model_name="metadata-fixture-only",
                    model_version="no-descriptor",
                    embedding_ciphertext=b"\x00",
                    encryption_key_id="inert-fixture",
                    embedding_dimension=1,
                )
            )
    list_path = f"/api/v1/face-templates?student_id={TARGET_STUDENT_ID}"
    template_id = _request("GET", list_path).json()["items"][0]["id"]
    revoke_path = f"/api/v1/face-templates/{template_id}/revoke"
    for reason in ("    ", "123456789", "x" * 121):
        assert _request("POST", revoke_path, body={"reason": reason}).status_code == 422
    assert len(_request("GET", list_path).json()["items"]) == 2
    with factory() as session:
        assert (
            session.scalar(
                select(AuditLog).where(AuditLog.action == "face_template.revoked")
            )
            is None
        )

    reason = "Verifikasi audit dengan metadata sintetis"
    revoked = _request("POST", revoke_path, body={"reason": f"  {reason}  "})
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked_templates"] == 2
    assert "reason" not in revoked.json()
    assert reason not in _request("GET", list_path + "&include_revoked=true").text
    with factory() as session:
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "face_template.revoked")
        )
        assert audit is not None and audit.entity_id == batch
        assert audit.after_state is not None and audit.after_state["reason"] == reason


def test_additional_batch_requires_review_of_same_student_and_preserves_original(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
) -> None:
    factory, _ = enrollment_runtime
    files = _captures()
    token = _review(files).json()["review_token"]
    assert _confirm(token, files).status_code == 201
    assert _review(files).status_code == 409
    data = {"student_id": str(TARGET_STUDENT_ID), "additional": "true"}
    review = _request("POST", CAPTURE_PATH + "/review", data=data, files=files)
    assert review.status_code == 200
    data.update(review_token=review.json()["review_token"], confirmed="true")
    for _ in range(2):
        assert (
            _request(
                "POST", CAPTURE_PATH + "/confirm", data=data, files=files
            ).status_code
            == 201
        )
    with factory() as session:
        rows = session.scalars(
            select(FaceTemplate).where(FaceTemplate.revoked_at.is_(None))
        ).all()
        assert len(rows) == 8
        assert len({r.enrollment_batch_id for r in rows}) == 2
    assert (
        _request("POST", CAPTURE_PATH + "/review", data=data, files=files).status_code
        == 409
    )


def test_additional_rejects_foreign_face_and_mode_switch(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, _ = enrollment_runtime
    files = _captures()
    token = _review(files).json()["review_token"]
    assert _confirm(token, files).status_code == 201
    data = {"student_id": str(TARGET_STUDENT_ID), "additional": "true"}
    token = _request("POST", CAPTURE_PATH + "/review", data=data, files=files).json()[
        "review_token"
    ]
    assert _confirm(token, files).status_code == 409
    monkeypatch.setattr(enrollment_templates, "cosine_similarity", lambda *_args: 0.0)
    data.update(review_token=token, confirmed="true")
    result = _request("POST", CAPTURE_PATH + "/confirm", data=data, files=files)
    assert result.status_code == 409
    assert result.json()["error"]["code"] == "additional_identity_mismatch"
    with factory() as session:
        assert len(session.scalars(select(FaceTemplate)).all()) == 4


@pytest.mark.parametrize(
    "enrollment_db_url", [False, True], ids=["sqlite", "postgresql"], indirect=True
)
def test_second_camera_only_keeps_reviewed_matches_and_rechecks_outliers(
    enrollment_runtime: tuple[sessionmaker[Session], SyntheticEnrollmentProcessor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, processor = enrollment_runtime
    files = _captures(4)
    assert _review_then_confirm(files).status_code == 201
    process = processor.process
    outliers = {1}

    def camera(image_bytes: bytes, *, model_version: str) -> EnrollmentFrameResult:
        frame = process(image_bytes, model_version=model_version)
        if image_bytes[0] in outliers:
            return replace(frame, embedding=(0.0, 1.0, 0.0))
        return frame

    monkeypatch.setattr(processor, "process", camera)
    data = {"student_id": str(TARGET_STUDENT_ID), "additional": "true"}
    preview = _request("POST", CAPTURE_PATH + "/review", data=data, files=files)
    assert preview.status_code == 200
    body = preview.json()
    assert (
        body["accepted_frames"],
        body["rejected_frames"],
        body["template_count"],
    ) == (3, 1, 3)
    assert body["frame_issues"][0]["field"] == "Foto 2"
    assert body["frame_issues"][0]["code"] == "reference_unmatched"
    data.update(confirmed="true", review_token=body["review_token"])

    def confirm() -> httpx.Response:
        return _request("POST", CAPTURE_PATH + "/confirm", data=data, files=files)

    outliers = {0}
    assert confirm().json()["error"]["code"] == "enrollment_review_changed"
    outliers = {0, 1}
    assert confirm().json()["error"]["code"] == "additional_identity_mismatch"
    outliers = {1}
    with monkeypatch.context() as conflict:

        def detect_conflict(
            *args: object,
            new_embeddings: tuple[tuple[float, ...], ...],
            **kwargs: object,
        ) -> int:
            return int((0.0, 1.0, 0.0) in new_embeddings)

        conflict.setattr(
            enrollment_templates, "_count_duplicate_lookalikes", detect_conflict
        )
        assert confirm().json()["error"]["code"] == "additional_conflict"
    result = confirm()
    assert result.status_code == 201
    assert confirm().json() == result.json()
    with factory() as db:
        rows = db.scalars(select(FaceTemplate)).all()
        assert len(rows) == 7
        batch_id = UUID(result.json()["enrollment_batch_id"])
        assert sorted(
            round(float(str(row.quality_metadata["score"])), 1)
            for row in rows
            if row.enrollment_batch_id == batch_id
        ) == [0.7, 0.9, 1.0]
