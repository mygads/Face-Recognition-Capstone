"""PIN-issued, purpose-specific Web Central capture grants.

A display token is never a capture credential. Grants contain no student data,
are limited to one laboratory and expire without automatic extension.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid4

import jwt
from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from presensi_api.api.errors import ApiProblem
from presensi_api.api.security.config import AuthSettings
from presensi_api.api.security.dependencies import get_auth_settings, oauth2_scheme
from presensi_api.db.models import Laboratory
from presensi_api.db.session import get_db_session
from presensi_api.deployment_profile import require_web_profile

TOKEN_USE = "web_kiosk_capture"


@dataclass(frozen=True)
class KioskCaptureGrant:
    id: UUID
    laboratory_id: UUID
    pin_version: str
    expires_at: datetime


def _pin_version(lab: Laboratory, settings: AuthSettings) -> str:
    return hmac.new(
        settings.signing_secret.encode(),
        f"{TOKEN_USE}:{lab.id}:{lab.display_pin_hash}".encode(),
        hashlib.sha256,
    ).hexdigest()


def issue_kiosk_capture_grant(lab: Laboratory, settings: AuthSettings, ttl: int) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(lab.id),
            "jti": str(uuid4()),
            "pin_version": _pin_version(lab, settings),
            "iat": now,
            "exp": now + timedelta(seconds=min(ttl, 43200)),
            "iss": settings.issuer,
            "token_use": TOKEN_USE,
        },
        settings.signing_secret,
        algorithm="HS256",
    )


def invalid_grant() -> ApiProblem:
    return ApiProblem(
        401,
        "kiosk_capture_invalid",
        "Aktivasi presensi berakhir. Masukkan PIN kembali.",
    )


def validate_grant(
    db: Session, grant: KioskCaptureGrant, *, lock: bool = False
) -> Laboratory:
    query = select(Laboratory).where(Laboratory.id == grant.laboratory_id)
    if lock:
        query = query.with_for_update()
    lab = db.scalar(query.execution_options(populate_existing=True))
    if (
        lab is None
        or not lab.is_active
        or not lab.display_pin_hash
        or grant.expires_at <= datetime.now(UTC)
        or not hmac.compare_digest(
            grant.pin_version, _pin_version(lab, get_auth_settings())
        )
    ):
        raise invalid_grant()
    return lab


def get_kiosk_capture_grant(
    token: Annotated[str, Depends(oauth2_scheme)],
    settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    db: Annotated[Session, Depends(get_db_session)],
) -> KioskCaptureGrant:
    require_web_profile()
    try:
        claims = jwt.decode(
            token,
            settings.signing_secret,
            algorithms=["HS256"],
            issuer=settings.issuer,
            options={
                "require": [
                    "sub",
                    "jti",
                    "iat",
                    "exp",
                    "iss",
                    "token_use",
                    "pin_version",
                ]
            },
        )
        if claims["token_use"] != TOKEN_USE or not isinstance(
            claims["pin_version"], str
        ):
            raise invalid_grant()
        grant = KioskCaptureGrant(
            UUID(claims["jti"]),
            UUID(claims["sub"]),
            claims["pin_version"],
            datetime.fromtimestamp(claims["exp"], UTC),
        )
    except (
        jwt.InvalidTokenError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
    ) as exc:
        raise invalid_grant() from exc
    validate_grant(db, grant)
    return grant
