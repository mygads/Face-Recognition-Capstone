"""Synthetic supervised web-capture contracts; no real images or identities."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker
from test_device_runtime import (  # noqa: F401
    DEVICE_ID,
    MODEL_NAME,
    MODEL_VERSION,
    SESSION_ID,
    STUDENT_ID,
    TOKEN,
    runtime_database,
)

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.passwords import hash_password
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.api.v1.routers import browser_capture
from presensi_api.biometric_crypto import FaceTemplateKeyring
from presensi_api.browser_capture_service import InternalDecision
from presensi_api.db.models import (
    AttendanceRecord,
    AttendanceSession,
    BrowserCaptureLease,
    ClassStudent,
    Device,
    FaceTemplate,
    Laboratory,
    PracticumSchedule,
    RecognitionEvent,
    Role,
    SessionStudent,
    Student,
    User,
    UserRole,
)
from presensi_api.main import app
from recognition_core.browser_protocol import pack_frames

pytestmark = pytest.mark.parametrize(
    "runtime_database", ["sqlite", "postgresql"], indirect=True
)

ROOT = "/api/v1/browser-capture"
# Framing markers only. Actual JPEG decode is independently exercised in AI tests.
BODY = pack_frames(tuple(b"\xff\xd8" + bytes([i]) + b"\xff\xd9" for i in range(5)))
BINARY = {"Content-Type": "application/octet-stream"}


@pytest.fixture
def web_db(
    runtime_database: tuple[sessionmaker[Session], dict[str, Any]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[tuple[TestClient, sessionmaker[Session], AuthenticatedUser], None, None]:  # noqa: F811
    factory, _ = runtime_database
    monkeypatch.setenv("PRESENSI_LOCAL_AI_PROFILE", "web-central")
    monkeypatch.setenv("PRESENSI_WEB_CAPTURE_APPROVED", "true")
    monkeypatch.setenv(
        "PRESENSI_WEB_CAPTURE_SHARED_SECRET",
        "synthetic-web-capture-test-credential-only",
    )
    monkeypatch.setenv("PRESENSI_ENROLLMENT_MODEL_VERSION", MODEL_VERSION)
    monkeypatch.setattr(browser_capture, "MIN_ATTEMPT_INTERVAL", 0.0)
    with factory.begin() as db:
        session = db.get(AttendanceSession, SESSION_ID)
        assert session is not None
        schedule = db.get(PracticumSchedule, session.practicum_schedule_id)
        assert schedule is not None
        teacher = db.get(User, schedule.teacher_user_id)
        assert teacher is not None
        role = Role(code="TEACHER", name="Teacher")
        db.add(role)
        db.flush()
        db.add(UserRole(user_id=teacher.id, role_id=role.id))
        principal = AuthenticatedUser(
            id=teacher.id,
            email=teacher.email,
            full_name=teacher.full_name,
            roles=frozenset({RoleCode.TEACHER}),
        )
        second = Student(
            id=uuid4(), student_number="SYN-002", full_name="Synthetic Second"
        )
        db.add(second)
        db.flush()
        db.add(
            SessionStudent(
                session_id=SESSION_ID,
                student_id=second.id,
                student_number_snapshot=second.student_number,
                full_name_snapshot=second.full_name,
            )
        )
        db.execute(delete(FaceTemplate))
        keyring = FaceTemplateKeyring.from_environment()
        for index, student_id in enumerate((STUDENT_ID, second.id)):
            vector = tuple(1.0 if i == index else 0.0 for i in range(128))
            template_id = uuid4()
            encrypted = keyring.encrypt(
                vector,
                template_id=template_id,
                student_id=student_id,
                model_name=MODEL_NAME,
                model_version=MODEL_VERSION,
            )
            db.add(
                FaceTemplate(
                    id=template_id,
                    student_id=student_id,
                    model_name=MODEL_NAME,
                    model_version=MODEL_VERSION,
                    embedding_ciphertext=encrypted.ciphertext,
                    encryption_key_id=encrypted.key_id,
                    embedding_dimension=encrypted.dimension,
                    quality_metadata={"synthetic": True},
                )
            )
    app.dependency_overrides[get_current_user] = lambda: principal
    client = TestClient(app, raise_server_exceptions=True)
    try:
        yield client, factory, principal
    finally:
        client.close()


def _fake(**kwargs: Any) -> InternalDecision:
    return InternalDecision(
        attempt_id=kwargs["attempt_id"],
        revision=kwargs["revision"],
        model_version=kwargs["version"],
        accepted=True,
        student_id=STUDENT_ID,
        confidence=0.95,
        margin=0.1,
        liveness_score=0.9,
        reason=None,
    )


def _lease(client: TestClient) -> str:
    result = client.post(
        ROOT + "/leases", json={"session_id": str(SESSION_ID), "supervised": True}
    )
    assert result.status_code == 201, result.text
    return str(result.json()["id"])


def _scan(
    client: TestClient, lease: str, attempt: UUID | None = None
) -> tuple[UUID, dict[str, Any]]:
    attempt = attempt or uuid4()
    response = client.post(
        f"{ROOT}/leases/{lease}/attempts/{attempt}", content=BODY, headers=BINARY
    )
    assert response.status_code == 200, response.text
    return attempt, response.json()


def test_first_repeat_and_replay_preserve_record(
    web_db: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, _ = web_db
    calls = []

    def infer(**kwargs: Any) -> InternalDecision:
        calls.append(kwargs["attempt_id"])
        templates = kwargs["templates_loader"]()
        assert len(templates) == 2
        assert all(len(t["values"]) == 128 for t in templates)
        return _fake(**kwargs)

    monkeypatch.setattr(browser_capture, "request_inference", infer)
    lease = _lease(client)
    first_id, first = _scan(client, lease)
    assert first["outcome"] == "recorded", first
    assert first["student_number"] == "STUDENT-RUNTIME"
    assert first["status"] in {"present", "late"}
    _, replay = _scan(client, lease, first_id)
    assert replay == first
    _, repeat = _scan(client, lease)
    assert repeat["outcome"] == "already_recorded", repeat
    assert repeat["attendance_at"] == first["attendance_at"]
    assert repeat["status"] == first["status"]
    assert len(calls) == 2
    with factory() as db:
        assert db.query(AttendanceRecord).count() == 1
        assert db.query(RecognitionEvent).count() == 2
        assert (
            db.query(Device).filter(Device.deployment_profile == "WEB_CAPTURE").count()
            == 1
        )
        station = (
            db.query(Device).filter(Device.deployment_profile == "WEB_CAPTURE").one()
        )
        assert station.credential_hash is None
    assert client.get(f"{ROOT}/leases/{lease}/attempts/{first_id}").json() == first


@pytest.mark.parametrize("change", ["revoke", "close_session", "template_revoked"])
def test_inflight_change_cannot_mark_attendance(
    web_db: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    client, factory, _ = web_db
    lease = _lease(client)

    def infer(**kwargs: Any) -> InternalDecision:
        with factory.begin() as db:
            if change == "revoke":
                obj = db.get(BrowserCaptureLease, UUID(lease))
                assert obj is not None
                obj.revoked_at = datetime.now(UTC)
            elif change == "close_session":
                session = db.get(AttendanceSession, SESSION_ID)
                assert session is not None
                session.status = "closed"
                session.closed_at = datetime.now(UTC)
            else:
                template = db.scalar(
                    select(FaceTemplate).where(FaceTemplate.student_id == STUDENT_ID)
                )
                assert template is not None
                template.revoked_at = datetime.now(UTC)
        return _fake(**kwargs)

    monkeypatch.setattr(browser_capture, "request_inference", infer)
    _, result = _scan(client, lease)
    assert result["outcome"] not in {"recorded", "already_recorded"}, result
    assert result["student_name"] is None
    with factory() as db:
        assert db.query(AttendanceRecord).count() == 0


def test_profile_and_approval_guards(
    web_db: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = web_db
    assert client.get(ROOT + "/capabilities").json()["enabled"] is True
    monkeypatch.setenv("PRESENSI_WEB_CAPTURE_APPROVED", "false")
    assert (
        client.post(
            ROOT + "/leases", json={"session_id": str(SESSION_ID), "supervised": True}
        ).status_code
        == 409
    )
    monkeypatch.setenv("PRESENSI_LOCAL_AI_PROFILE", "edge")
    assert client.get(ROOT + "/capabilities").json()["deployment_profile"] == "AI_EDGE"
    assert (
        client.post(
            ROOT + "/leases", json={"session_id": str(SESSION_ID), "supervised": True}
        ).status_code
        == 409
    )
    monkeypatch.setenv("PRESENSI_LOCAL_AI_PROFILE", "web-central")
    assert (
        client.get(
            f"/api/v1/devices/{DEVICE_ID}/device-status",
            headers={"Authorization": "Bearer " + TOKEN, "X-Device-ID": str(DEVICE_ID)},
        ).status_code
        == 401
    )


def test_other_operator_cannot_read_or_use_lease(
    web_db: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
) -> None:
    client, _, _ = web_db
    lease = _lease(client)
    outsider = AuthenticatedUser(
        id=uuid4(),
        email="outsider@example.test",
        full_name="Synthetic Other",
        roles=frozenset({RoleCode.TEACHER}),
    )
    app.dependency_overrides[get_current_user] = lambda: outsider
    attempt = uuid4()
    path = f"{ROOT}/leases/{lease}/attempts/{attempt}"
    assert client.get(path).status_code == 404
    assert client.post(path, content=BODY, headers=BINARY).status_code == 404
    assert client.delete(f"{ROOT}/leases/{lease}").status_code == 404


def test_second_tab_and_malformed_burst(
    web_db: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
) -> None:
    client, factory, _ = web_db
    first, second = _lease(client), _lease(client)
    assert first != second
    path = f"{ROOT}/leases/{first}/attempts/{uuid4()}"
    assert client.post(path, content=BODY, headers=BINARY).status_code == 409
    path = f"{ROOT}/leases/{second}/attempts/{uuid4()}"
    assert client.post(path, content=b"invalid", headers=BINARY).status_code == 422
    assert client.post(
        path, json={"student_id": str(STUDENT_ID), "status": "present"}
    ).status_code in {415, 422}
    assert client.delete(f"{ROOT}/leases/{second}").status_code == 204
    with factory() as db:
        assert db.query(AttendanceRecord).count() == 0


def test_identity_preview_requires_enrollment_scope(
    web_db: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = web_db

    def unexpected(**kwargs: Any) -> InternalDecision:
        raise AssertionError("Unauthorized identity preview must not invoke AI")

    monkeypatch.setattr(browser_capture, "request_inference", unexpected)
    assert (
        client.post(
            ROOT + "/identity-preview?supervised=true", content=BODY, headers=BINARY
        ).status_code
        == 403
    )


@pytest.fixture
def preview_admin(
    web_db: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
) -> tuple[TestClient, sessionmaker[Session], AuthenticatedUser]:
    client, factory, principal = web_db
    with factory.begin() as db:
        role = db.scalar(select(Role).where(Role.code == "ADMIN"))
        if role is None:
            role = Role(code="ADMIN", name="Admin")
            db.add(role)
            db.flush()
        db.merge(UserRole(user_id=principal.id, role_id=role.id))
        session = db.get(AttendanceSession, SESSION_ID)
        assert session is not None
        schedule = db.get(PracticumSchedule, session.practicum_schedule_id)
        assert schedule is not None
        for member in db.scalars(
            select(SessionStudent).where(SessionStudent.session_id == SESSION_ID)
        ).all():
            db.merge(
                ClassStudent(class_id=schedule.class_id, student_id=member.student_id)
            )
    admin = AuthenticatedUser(
        id=principal.id,
        email=principal.email,
        full_name=principal.full_name,
        roles=frozenset({RoleCode.ADMIN}),
    )
    app.dependency_overrides[get_current_user] = lambda: admin
    return client, factory, admin


def test_identity_preview_is_read_only_and_approved(
    preview_admin: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, _ = preview_admin
    calls: list[UUID] = []

    def infer(**kwargs: Any) -> InternalDecision:
        calls.append(kwargs["attempt_id"])
        assert len(kwargs["templates_loader"]()) == 2
        return _fake(**kwargs)

    monkeypatch.setattr(browser_capture, "request_inference", infer)
    with factory() as db:
        before = [
            db.query(table).count()
            for table in (
                AttendanceRecord,
                RecognitionEvent,
                BrowserCaptureLease,
                Device,
            )
        ]
    assert (
        client.post(
            ROOT + "/identity-preview", content=BODY, headers=BINARY
        ).status_code
        == 422
    )
    monkeypatch.setenv("PRESENSI_WEB_CAPTURE_APPROVED", "false")
    assert (
        client.post(
            ROOT + "/identity-preview?supervised=true", content=BODY, headers=BINARY
        ).status_code
        == 409
    )
    assert not calls
    monkeypatch.setenv("PRESENSI_WEB_CAPTURE_APPROVED", "true")
    response = client.post(
        ROOT + "/identity-preview?supervised=true", content=BODY, headers=BINARY
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["outcome"] == "verified"
    assert result["student_number"] == "STUDENT-RUNTIME"
    assert result["class_names"]
    assert "no-store" in response.headers["cache-control"]
    assert len(calls) == 1
    with factory() as db:
        assert before == [
            db.query(table).count()
            for table in (
                AttendanceRecord,
                RecognitionEvent,
                BrowserCaptureLease,
                Device,
            )
        ]


def test_identity_preview_waits_for_free_slot_without_inference(
    preview_admin: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = preview_admin
    now = 0.0
    monkeypatch.setattr(
        "presensi_api.api.security.request_rate_limit.monotonic", lambda: now
    )
    monkeypatch.setattr(app.state, "identity_previews_per_minute", 1)
    monkeypatch.setattr(browser_capture, "request_inference", _fake)
    path = ROOT + "/identity-preview?supervised=true"
    first = client.post(path, content=BODY, headers=BINARY)
    assert first.status_code == 200
    assert first.headers["x-preview-interval"] == "60"
    now = 53.2
    with monkeypatch.context() as blocked:
        blocked.setattr(
            browser_capture, "request_inference", lambda **kw: pytest.fail("over quota")
        )
        response = client.post(path, content=BODY, headers=BINARY)
        assert response.status_code == 429
        assert response.headers["retry-after"] == "7"
        assert response.json()["error"]["code"] == "preview_rate_limit"
    now = 60.0
    assert client.post(path, content=BODY, headers=BINARY).status_code == 200


def test_identity_preview_does_not_disclose_out_of_scope_response(
    preview_admin: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = preview_admin

    def infer(**kwargs: Any) -> InternalDecision:
        result = _fake(**kwargs)
        return result.model_copy(update={"student_id": uuid4()})

    monkeypatch.setattr(browser_capture, "request_inference", infer)
    response = client.post(
        ROOT + "/identity-preview?supervised=true", content=BODY, headers=BINARY
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "preview_scope_changed"


def test_pin_grant_is_separate_from_display_and_staff_and_records_once(
    web_db: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, _ = web_db
    monkeypatch.setenv("JWT_SECRET", "synthetic-pin-capture-test-secret-1234567890")
    with factory.begin() as db:
        session = db.get(AttendanceSession, SESSION_ID)
        assert session is not None
        schedule = db.get(PracticumSchedule, session.practicum_schedule_id)
        assert schedule is not None
        lab = db.get(Laboratory, schedule.laboratory_id)
        assert lab is not None
        lab.display_pin_hash = hash_password("7329")
        lab_id = lab.id
        other = Laboratory(
            code="PIN-OTHER",
            name="Other synthetic lab",
            display_pin_hash=hash_password("7329"),
        )
        db.add(other)
        db.flush()
        other_id = other.id

    def activate(laboratory_id: UUID, supervised: bool = True) -> dict[str, Any]:
        response = client.post(
            "/api/v1/public/display/session",
            json={
                "laboratory_id": str(laboratory_id),
                "pin": "7329",
                "supervised_capture": supervised,
            },
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert isinstance(result, dict)
        return result

    assert activate(lab_id, False)["capture_token"] is None
    activation = activate(lab_id)
    grant = {"Authorization": "Bearer " + activation["capture_token"]}
    other_grant = {"Authorization": "Bearer " + activate(other_id)["capture_token"]}
    display = {"Authorization": "Bearer " + activation["display_token"]}
    payload = {"session_id": str(SESSION_ID), "supervised": True}
    root = ROOT + "/kiosk"
    assert client.get(root + "/capabilities").status_code == 401
    assert client.get(root + "/capabilities", headers=display).status_code == 401
    assert client.get(root + "/capabilities", headers=grant).json()["enabled"]
    assert (
        client.post(root + "/leases", headers=other_grant, json=payload).status_code
        == 404
    )
    monkeypatch.setenv("PRESENSI_WEB_CAPTURE_APPROVED", "false")
    assert client.post(root + "/leases", headers=grant, json=payload).status_code == 409
    monkeypatch.setenv("PRESENSI_WEB_CAPTURE_APPROVED", "true")
    # The actual staff-auth dependency must not accept the purpose-specific token.
    app.dependency_overrides.pop(get_current_user, None)
    assert client.get(ROOT + "/capabilities", headers=grant).status_code == 401
    assert client.get("/api/v1/auth/me", headers=grant).status_code == 401
    assert client.get("/api/v1/public/display", headers=grant).status_code == 401
    assert (
        client.post(
            ROOT + "/identity-preview?supervised=true",
            content=BODY,
            headers={**BINARY, **grant},
        ).status_code
        == 401
    )
    opened = client.post(root + "/leases", headers=grant, json=payload)
    assert opened.status_code == 201, opened.text
    lease_id = opened.json()["id"]
    with factory() as db:
        lease = db.get(BrowserCaptureLease, UUID(lease_id))
        assert (
            lease is not None
            and lease.actor_id is None
            and lease.kiosk_grant_id is not None
        )
    monkeypatch.setattr(browser_capture, "request_inference", _fake)
    attempt = uuid4()
    route = f"{root}/leases/{lease_id}/attempts/{attempt}"
    result = client.post(route, content=BODY, headers={**BINARY, **grant})
    assert result.status_code == 200, result.text
    assert result.json()["outcome"] == "recorded", result.text
    assert result.json()["student_number"] == "STUDENT-RUNTIME"
    assert (
        client.post(route, content=BODY, headers={**BINARY, **grant}).json()
        == result.json()
    )
    assert client.get(route, headers=other_grant).status_code == 404
    with factory() as db:
        assert db.query(AttendanceRecord).count() == 1
    # Refresh replaces only this grant's lease, not another browser's grant.
    reopened = client.post(root + "/leases", headers=grant, json=payload)
    assert reopened.status_code == 201, reopened.text
    assert reopened.json()["id"] != lease_id
    with factory() as db:
        old = db.get(BrowserCaptureLease, UUID(lease_id))
        assert old is not None and old.revoked_at is not None
    with factory.begin() as db:
        lab = db.get(Laboratory, lab_id)
        assert lab is not None
        lab.display_pin_hash = hash_password("8429")
    assert client.get(root + "/capabilities", headers=grant).status_code == 401
    assert client.post(root + "/leases", headers=grant, json=payload).status_code == 401


def test_identity_preview_can_run_with_no_attendance_session_open(
    preview_admin: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, _ = preview_admin
    with factory.begin() as db:
        session = db.get(AttendanceSession, SESSION_ID)
        assert session is not None
        session.status = "closed"
        session.closed_at = datetime.now(UTC)
        db.execute(delete(SessionStudent))

    def infer(**kwargs: Any) -> InternalDecision:
        assert kwargs["session_id"] != SESSION_ID
        assert len(kwargs["templates_loader"]()) == 2
        return _fake(**kwargs)

    monkeypatch.setattr(browser_capture, "request_inference", infer)
    result = client.post(
        ROOT + "/identity-preview?supervised=true", content=BODY, headers=BINARY
    )
    assert result.status_code == 200, result.text
    assert result.json()["outcome"] == "verified"
    assert result.json()["student_number"] == "STUDENT-RUNTIME"
    assert result.json()["student_name"]
    assert result.json()["class_names"]
    with factory() as db:
        assert db.query(BrowserCaptureLease).count() == 0
        assert db.query(AttendanceRecord).count() == 0
        assert db.query(RecognitionEvent).count() == 0


def test_preview_retry_only_returns_safe_guidance(
    preview_admin: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = preview_admin

    def reject(**kwargs: Any) -> InternalDecision:
        return _fake(**kwargs).model_copy(
            update={"accepted": False, "student_id": None, "reason": reason}
        )

    monkeypatch.setattr(browser_capture, "request_inference", reject)
    for reason, cue in (
        ("no_roster_match", "no_roster_match"),
        ("frame_blurry", "frame_blurry"),
        ("liveness_below_threshold", "face_not_verified"),
        ("awaiting_consensus", "face_not_verified"),
    ):
        response = client.post(
            ROOT + "/identity-preview?supervised=true", content=BODY, headers=BINARY
        )
        assert response.status_code == 200
        assert response.json() == {
            "outcome": "retry",
            "reason": cue,
            "student_name": None,
            "student_number": None,
            "class_names": [],
        }


def test_camera_feedback_safe_on_retry_and_replay(
    web_db: tuple[TestClient, sessionmaker[Session], AuthenticatedUser],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, factory, _ = web_db
    lease = _lease(client)

    def reject(**kwargs: Any) -> InternalDecision:
        return InternalDecision(
            attempt_id=kwargs["attempt_id"],
            revision=kwargs["revision"],
            model_version=kwargs["version"],
            accepted=False,
            student_id=None,
            confidence=None,
            margin=None,
            liveness_score=None,
            reason=reason,
        )

    monkeypatch.setattr(browser_capture, "request_inference", reject)
    for reason, expected in (
        ("frame_blurry", "frame_blurry"),
        ("no_roster_match", "no_roster_match"),
        ("top1_below_threshold", "face_not_verified"),
        ("liveness_below_threshold", "face_not_verified"),
        ("inference_busy", "face_not_verified"),
    ):
        attempt, receipt = _scan(client, lease)
        assert receipt["outcome"] == "retry"
        assert receipt["reason"] == expected
        assert receipt.get("student_name") is None
        assert client.get(f"{ROOT}/leases/{lease}/attempts/{attempt}").json() == receipt
    with factory() as db:
        assert db.query(AttendanceRecord).count() == 0
