"""Regresi: registrasi kiosk layar + reset PIN (audit memakai id baris)."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from uuid import UUID

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from presensi_api.api.security.config import AuthSettings
from presensi_api.api.security.dependencies import get_auth_settings, get_current_user
from presensi_api.api.security.passwords import hash_password
from presensi_api.api.security.roles import AuthenticatedUser, RoleCode
from presensi_api.db.base import Base
from presensi_api.db.models import Device, KioskScreen, Laboratory, User
from presensi_api.db.session import get_db_session
from presensi_api.main import app


@pytest.fixture
def kiosk_database() -> Generator[sessionmaker[Session], None, None]:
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
    principal = AuthenticatedUser(
        id=UUID(int=43),
        email="admin@example.test",
        full_name="Test Admin",
        roles=frozenset({RoleCode.ADMIN}),
    )
    app.dependency_overrides[get_current_user] = lambda: principal
    with factory.begin() as session:
        session.add(
            User(
                id=principal.id,
                email=principal.email,
                full_name=principal.full_name,
                password_hash="unused-test-hash",
            )
        )
        lab = Laboratory(code="LAB-UJI", name="Lab Uji")
        session.add(lab)
        session.flush()
        session.add(
            Device(
                laboratory_id=lab.id,
                name="edge-pc-uji-01",
                device_type="edge_pc",
                deployment_profile="AI_EDGE",
            )
        )
    yield factory
    app.dependency_overrides.clear()
    engine.dispose()


def post_json(path: str, payload: dict[str, object]) -> httpx.Response:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.post(path, json=payload)

    return asyncio.run(send())


def request(
    method: str, path: str, payload: dict[str, object] | None = None
) -> httpx.Response:
    async def send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.request(method, path, json=payload)

    return asyncio.run(send())


def test_kiosk_pagination_stabilizes_identical_display_names(
    kiosk_database: sessionmaker[Session],
) -> None:
    with kiosk_database.begin() as session:
        lab = session.query(Laboratory).one()
        for number in (3, 1, 2):
            device = Device(
                laboratory_id=lab.id,
                name=f"edge-pc-uji-{number + 1}",
                device_type="edge_pc",
                deployment_profile="AI_EDGE",
            )
            session.add(device)
            session.flush()
            session.add(
                KioskScreen(
                    id=UUID(int=number),
                    laboratory_id=lab.id,
                    device_id=device.id,
                    display_name="Nama layar sama",
                )
            )
    actual = [
        request("GET", f"/api/v1/kiosks?limit=1&offset={offset}") for offset in range(3)
    ]
    assert [page.status_code for page in actual] == [200, 200, 200]
    assert [page.json()["pagination"]["total"] for page in actual] == [3, 3, 3]
    assert [page.json()["items"][0]["id"] for page in actual] == [
        str(UUID(int=number)) for number in (1, 2, 3)
    ]


def test_kiosk_patch_preserves_omitted_camera_label_and_clears_null(
    kiosk_database: sessionmaker[Session],
) -> None:
    with kiosk_database() as session:
        laboratory = session.query(Laboratory).one()
        device = session.query(Device).one()
        lab_id, device_id = str(laboratory.id), str(device.id)
    created = post_json(
        "/api/v1/kiosks",
        {
            "device_id": device_id,
            "laboratory_id": lab_id,
            "display_name": "Layar uji",
            "camera_label": "Kamera depan",
        },
    )
    assert created.status_code == 201
    path = f"/api/v1/kiosks/{created.json()['id']}"

    patched = request("PATCH", path, {"token_ttl_hours": 4})
    assert patched.status_code == 200
    assert patched.json()["camera_label"] == "Kamera depan"
    assert patched.json()["token_ttl_hours"] == 4

    cleared = request("PATCH", path, {"camera_label": None})
    assert cleared.status_code == 200
    assert cleared.json()["camera_label"] is None
    reread = request("GET", "/api/v1/kiosks")
    assert reread.status_code == 200
    assert reread.json()["items"][0]["camera_label"] is None
    assert reread.json()["items"][0]["token_ttl_hours"] == 4


def test_kiosk_token_ttl_hours_crud_and_session(
    kiosk_database: sessionmaker[Session],
) -> None:
    """TTL per kiosk: create/patch validasi 1..12, sesi+rotasi memakainya."""
    from presensi_api.api.security.config import AuthSettings as _AuthSettings
    from presensi_api.api.security.dependencies import get_auth_settings as _gas

    app.dependency_overrides[_gas] = lambda: _AuthSettings(signing_secret="k" * 40)
    try:
        with kiosk_database() as session:
            lab = session.query(Laboratory).one()
            dev = session.query(Device).one()
            lab_id, dev_id = str(lab.id), str(dev.id)

        bad = post_json(
            "/api/v1/kiosks",
            {
                "device_id": dev_id,
                "laboratory_id": lab_id,
                "display_name": "Kiosk TTL",
                "token_ttl_hours": 99,
            },
        )
        assert bad.status_code == 422, bad.text

        created = post_json(
            "/api/v1/kiosks",
            {
                "device_id": dev_id,
                "laboratory_id": lab_id,
                "display_name": "Kiosk TTL",
                "token_ttl_hours": 2,
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["token_ttl_hours"] == 2
        kiosk_id = created.json()["id"]

        async def call(
            method: str, path: str, payload: dict[str, object] | None = None
        ) -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                if method == "PATCH":
                    return await client.patch(path, json=payload)
                return await client.post(path, json=payload)

        patched = asyncio.run(
            call("PATCH", f"/api/v1/kiosks/{kiosk_id}", {"token_ttl_hours": 8})
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["token_ttl_hours"] == 8

        reset = asyncio.run(call("POST", f"/api/v1/kiosks/{kiosk_id}/pin"))
        assert reset.status_code in (200, 201), reset.text
        pin = reset.json()["temporary_pin"]

        opened = asyncio.run(
            call(
                "POST",
                "/api/v1/public/kiosk-display/session",
                {"device_id": dev_id, "pin": pin},
            )
        )
        assert opened.status_code == 200, opened.text
        assert opened.json()["expires_in_seconds"] == 8 * 3600

        rotated = asyncio.run(
            call(
                "POST",
                "/api/v1/public/kiosk-display/rotate",
                {"display_token": opened.json()["display_token"]},
            )
        )
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["expires_in_seconds"] == 8 * 3600

        cleared = asyncio.run(
            call("PATCH", f"/api/v1/kiosks/{kiosk_id}", {"token_ttl_hours": None})
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["token_ttl_hours"] is None

        opened_default = asyncio.run(
            call(
                "POST",
                "/api/v1/public/kiosk-display/session",
                {"device_id": dev_id, "pin": pin},
            )
        )
        assert opened_default.status_code == 200, opened_default.text
        assert opened_default.json()["expires_in_seconds"] == 4 * 3600
    finally:
        app.dependency_overrides.pop(_gas, None)


def test_register_kiosk_writes_audit_with_row_id(
    kiosk_database: sessionmaker[Session],
) -> None:
    with kiosk_database() as session:
        lab = session.query(Laboratory).one()
        dev = session.query(Device).one()
        lab_id, dev_id = str(lab.id), str(dev.id)

    created = post_json(
        "/api/v1/kiosks",
        {
            "device_id": dev_id,
            "laboratory_id": lab_id,
            "display_name": "Kiosk Uji",
            "camera_label": "Pintu masuk",
        },
    )
    assert created.status_code == 201, created.text
    kiosk_id = created.json()["id"]
    assert created.json()["has_pin"] is False

    # Duplikat perangkat+lab ditolak, bukan 500.
    duplicate = post_json(
        "/api/v1/kiosks",
        {"device_id": dev_id, "laboratory_id": lab_id, "display_name": "Kiosk Uji 2"},
    )
    assert duplicate.status_code == 409

    # Reset PIN mengembalikan PIN sekali tampil dan menandai has_pin.
    async def reset() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.post(f"/api/v1/kiosks/{kiosk_id}/pin")

    pin = asyncio.run(reset())
    assert pin.status_code in (200, 201), pin.text
    assert len(pin.json()["temporary_pin"]) == 6

    from presensi_api.db.models import AuditLog, KioskScreen

    with kiosk_database() as session:
        row = session.get(KioskScreen, UUID(kiosk_id))
        assert row is not None and row.pin_hash
        audits = (
            session.query(AuditLog).filter(AuditLog.entity_type == "kiosk_screen").all()
        )
        assert audits, "registrasi kiosk harus tercatat di audit"
        assert {str(a.entity_id) for a in audits} == {kiosk_id}


def test_remove_lab_display_pin_revokes_active_sessions_and_blocks_new_login(
    kiosk_database: sessionmaker[Session],
) -> None:
    app.dependency_overrides[get_auth_settings] = lambda: AuthSettings(
        signing_secret="p" * 40
    )
    try:
        with kiosk_database.begin() as session:
            lab = session.query(Laboratory).one()
            lab.display_pin_hash = hash_password("1234")
            lab_id = str(lab.id)

        opened = post_json(
            "/api/v1/public/display/session",
            {"laboratory_id": lab_id, "pin": "1234"},
        )
        assert opened.status_code == 200, opened.text

        removed = request("DELETE", f"/api/v1/laboratories/{lab_id}/display-pin")
        assert removed.status_code == 200, removed.text
        assert removed.json()["has_display_pin"] is False

        token = opened.json()["display_token"]
        snapshot = request("GET", f"/api/v1/public/display?token={token}")
        assert snapshot.status_code == 401
        assert snapshot.json()["error"]["code"] == "display_token_invalid"

        relogin = post_json(
            "/api/v1/public/display/session",
            {"laboratory_id": lab_id, "pin": "1234"},
        )
        assert relogin.status_code == 403
        assert relogin.json()["error"]["code"] == "display_pin_not_set"
    finally:
        app.dependency_overrides.pop(get_auth_settings, None)
