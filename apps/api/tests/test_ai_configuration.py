from __future__ import annotations

import os
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, event, select, text
from sqlalchemy.engine.interfaces import DBAPICursor, ExecutionContext
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateSchema, DropSchema

from presensi_api.api.security.dependencies import get_current_user
from presensi_api.api.security.device_credentials import hash_device_credential
from presensi_api.api.security.request_rate_limit import SlidingWindowRateLimiter
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.api.v1.routers import ai_configuration
from presensi_api.db.base import Base
from presensi_api.db.models import (
    AuditLog,
    Device,
    Laboratory,
    RuntimeConfigurationVersion,
    User,
)
from presensi_api.db.session import get_db_session
from presensi_api.main import app
from presensi_api.runtime_configuration import save_configuration

DEVICE_ID = UUID("1ec0b107-6793-4a1a-b3ae-24273a334de5")
ADMIN_ID = UUID("20000000-0000-4000-8000-000000000001")
TOKEN = "synthetic-configuration-device-test-only"
LAB_ID = UUID("30000000-0000-4000-8000-000000000001")


@pytest.fixture
def edge_settings_client(
    request: pytest.FixtureRequest,
) -> Generator[TestClient, None, None]:
    namespace_engine = None
    schema = f"runtime_configuration_{uuid4().hex}"
    if getattr(request, "param", False):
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
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    with factory.begin() as session:
        session.add_all(
            [
                User(
                    id=ADMIN_ID,
                    email="admin@example.test",
                    full_name="Synthetic Admin",
                    password_hash="test-hash",
                ),
                Laboratory(id=LAB_ID, code="LAB-AI", name="AI Test Lab"),
            ]
        )
        session.flush()
        session.add(
            Device(
                id=DEVICE_ID,
                laboratory_id=LAB_ID,
                name="Synthetic Edge Device",
                device_type="edge_pc",
                deployment_profile="AI_EDGE",
                credential_hash=hash_device_credential(TOKEN),
                credential_expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        session.flush()

    app.dependency_overrides[get_db_session] = override_db
    app.state.test_session_factory = factory
    app.state.request_rate_limiter = SlidingWindowRateLimiter()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=ADMIN_ID,
        email="admin@example.test",
        full_name="Synthetic Admin",
        roles=frozenset({RoleCode.ADMIN}),
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        del app.state.test_session_factory
        engine.dispose()
        if namespace_engine is not None:
            with namespace_engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
            namespace_engine.dispose()


def test_admin_can_publish_edge_quality_defaults_without_thresholds(
    edge_settings_client: TestClient,
) -> None:
    response = edge_settings_client.put(
        f"/api/v1/admin/settings/devices/{DEVICE_ID}/ai-edge",
        json={
            "min_face_pixels": 80,
            "min_laplacian_variance": 45,
            "min_brightness": 25,
            "max_brightness": 235,
            "min_top1_similarity": None,
            "min_top1_top2_margin": None,
            "minimum_agreeing_frames": 3,
            "sample_every_n_frames": 5,
            "best_frame_count": 5,
            "max_history_frames": 10,
            "calibration_reference": None,
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["revision"] == 1
    assert result["apply_status"] == "pending"
    assert result["settings"]["min_top1_similarity"] is None
    assert result["settings"]["min_top1_top2_margin"] is None


def test_edge_thresholds_must_be_a_calibrated_pair(
    edge_settings_client: TestClient,
) -> None:
    response = edge_settings_client.put(
        f"/api/v1/admin/settings/devices/{DEVICE_ID}/ai-edge",
        json={
            "min_face_pixels": 80,
            "min_laplacian_variance": 45,
            "min_brightness": 25,
            "max_brightness": 235,
            "min_top1_similarity": 0.7,
            "min_top1_top2_margin": None,
            "minimum_agreeing_frames": 3,
            "sample_every_n_frames": 5,
            "best_frame_count": 5,
            "max_history_frames": 10,
            "calibration_reference": None,
        },
    )

    assert response.status_code == 422


def test_admin_can_pause_camera_and_action_is_audited(
    edge_settings_client: TestClient,
) -> None:
    response = edge_settings_client.put(
        f"/api/v1/devices/{DEVICE_ID}/camera-control",
        json={"enabled": False},
    )

    assert response.status_code == 200, response.text
    assert response.json()["camera_enabled"] is False
    with app.state.test_session_factory() as session:
        device = session.get(Device, DEVICE_ID)
        assert device is not None and device.camera_enabled is False
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "device.camera_disabled")
        )
        assert audit is not None
        assert audit.after_state == {"camera_enabled": False}


def test_edge_thresholds_reject_non_finite_numbers(
    edge_settings_client: TestClient,
) -> None:
    # Sent as a string because raw Infinity is not valid JSON; Pydantic
    # parses "inf" to float inf and must then reject it via allow_inf_nan.
    response = edge_settings_client.put(
        f"/api/v1/admin/settings/devices/{DEVICE_ID}/ai-edge",
        json={
            "min_face_pixels": 80,
            "min_laplacian_variance": 45,
            "min_brightness": 25,
            "max_brightness": 235,
            "min_top1_similarity": "inf",
            "min_top1_top2_margin": 0.1,
            "minimum_agreeing_frames": 3,
            "sample_every_n_frames": 5,
            "best_frame_count": 5,
            "max_history_frames": 10,
            "calibration_reference": None,
        },
    )
    assert response.status_code == 422


def _publish_edge_settings(client: TestClient, sample_every_n_frames: int) -> None:
    response = client.put(
        f"/api/v1/admin/settings/devices/{DEVICE_ID}/ai-edge",
        json={
            "min_face_pixels": 80,
            "min_laplacian_variance": 45,
            "min_brightness": 25,
            "max_brightness": 235,
            "minimum_agreeing_frames": 3,
            "sample_every_n_frames": sample_every_n_frames,
            "best_frame_count": 5,
            "max_history_frames": 10,
        },
    )
    assert response.status_code == 200, response.text


def _report_edge_status(
    client: TestClient,
    revision: int,
    status: str,
    error_code: str | None = None,
) -> tuple[int, str, str | None]:
    response = client.post(
        f"/api/v1/devices/{DEVICE_ID}/runtime-configuration/status",
        headers={"Authorization": f"Bearer {TOKEN}", "X-Device-ID": str(DEVICE_ID)},
        json={"revision": revision, "status": status, "error_code": error_code},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    return result["applied_revision"], result["apply_status"], result["error_code"]


@pytest.mark.parametrize("edge_settings_client", [False, True], indirect=True)
def test_delayed_device_config_status_cannot_replace_latest_outcome(
    edge_settings_client: TestClient,
) -> None:
    _publish_edge_settings(edge_settings_client, 3)
    _publish_edge_settings(edge_settings_client, 5)
    report = _report_edge_status
    client = edge_settings_client
    assert report(client, 2, "error", "apply_rejected") == (
        0,
        "error",
        "apply_rejected",
    )
    # A delayed success for v1 can improve progress but cannot erase v2's failure.
    assert report(client, 1, "applied") == (1, "error", "apply_rejected")
    assert report(client, 1, "error", "historical_failure") == (
        1,
        "error",
        "apply_rejected",
    )
    # Retrying the current revision can still recover it.
    assert report(client, 2, "applied") == (2, "applied", None)
    assert report(client, 1, "applied") == (2, "applied", None)
    assert report(client, 1, "error", "historical_failure") == (2, "applied", None)
    # Publishing a later version still resets its own status to pending.
    _publish_edge_settings(client, 7)
    assert report(client, 2, "applied") == (2, "pending", None)


@pytest.mark.parametrize("edge_settings_client", [True], indirect=True)
def test_device_ack_waits_for_concurrent_configuration_publication(
    edge_settings_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = edge_settings_client
    _publish_edge_settings(client, 3)
    publishing = Event()
    release = Event()
    ack_lock_query = Event()
    report_pid: int | None = None
    factory: sessionmaker[Session] = app.state.test_session_factory
    engine = cast(Engine, factory.kw["bind"])

    def hold_publication(
        session: Session,
        *,
        scope_key: str,
        settings: dict[str, object],
        actor: AuthenticatedUser,
    ) -> RuntimeConfigurationVersion:
        publishing.set()
        assert release.wait(5), "test did not release publication"
        return save_configuration(
            session, scope_key=scope_key, settings=settings, actor=actor
        )

    def see_ack_lock(
        conn: Connection,
        _cursor: DBAPICursor,
        statement: str,
        _parameters: object,
        _context: ExecutionContext | None,
        _executemany: bool,
    ) -> None:
        nonlocal report_pid
        if not publishing.is_set() or release.is_set() or "FOR UPDATE" not in statement:
            return
        if "devices" in statement:
            driver_connection = conn.connection.driver_connection
            assert driver_connection is not None
            report_pid = driver_connection.info.backend_pid
            ack_lock_query.set()

    monkeypatch.setattr(ai_configuration, "save_configuration", hold_publication)
    event.listen(engine, "before_cursor_execute", see_ack_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            publication = pool.submit(_publish_edge_settings, client, 5)
            try:
                assert publishing.wait(5)
                ack = pool.submit(_report_edge_status, client, 1, "applied")
                assert ack_lock_query.wait(5), "device acknowledgement did not lock"
                assert report_pid is not None
                deadline = monotonic() + 5
                with engine.connect() as observer:
                    while monotonic() < deadline:
                        if observer.scalar(
                            text("SELECT cardinality(pg_blocking_pids(:pid))"),
                            {"pid": report_pid},
                        ):
                            break
                        release.wait(0.01)
                    else:
                        pytest.fail("acknowledgement did not wait for publisher")
            finally:
                release.set()
            publication.result(timeout=5)
            assert ack.result(timeout=5) == (1, "pending", None)
    finally:
        event.remove(engine, "before_cursor_execute", see_ack_lock)
