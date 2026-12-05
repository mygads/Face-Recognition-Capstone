"""Server-only AI transport and gallery revisions for browser attendance."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import Any
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from presensi_api.api.errors import ApiProblem
from presensi_api.biometric_crypto import (
    BiometricCryptographyError,
    require_face_template_keyring,
)
from presensi_api.db.models import FaceTemplate, SessionStudent, Student
from presensi_api.session_lifecycle import as_utc
from recognition_core.browser_protocol import pack_internal

MODEL_NAME = "opencv-zoo-sface"
MAX_TEMPLATES = 3000


def approved() -> bool:
    return os.getenv("PRESENSI_WEB_CAPTURE_APPROVED", "false").strip().lower() == "true"


def shared_secret() -> str:
    secret = os.getenv("PRESENSI_WEB_CAPTURE_SHARED_SECRET", "")
    if len(secret) < 32 or not secret.isascii():
        raise ApiProblem(
            503, "web_ai_not_configured", "Konfigurasi server AI web belum siap."
        )
    return secret


def model_version() -> str:
    value = os.getenv("PRESENSI_ENROLLMENT_MODEL_VERSION", "").strip()
    if not value or len(value) > 80:
        raise ApiProblem(
            503, "web_ai_not_configured", "Versi model enrollment belum tersedia."
        )
    return value


def _template_query(session_id: UUID, version: str) -> Any:
    return (
        select(FaceTemplate)
        .join(
            SessionStudent,
            (SessionStudent.student_id == FaceTemplate.student_id)
            & (SessionStudent.session_id == session_id),
        )
        .join(Student, Student.id == FaceTemplate.student_id)
        .where(
            Student.is_active.is_(True),
            FaceTemplate.revoked_at.is_(None),
            FaceTemplate.model_name == MODEL_NAME,
            FaceTemplate.model_version == version,
        )
        .order_by(FaceTemplate.id)
        .limit(MAX_TEMPLATES + 1)
    )


def gallery_revision(
    db: Session, session_id: UUID, version: str, *, lock: bool = False
) -> str:
    # Check exact active template membership, not just a timestamp MAX.
    # Revocation, deactivation, enrollment or roster changes invalidate it.
    query = _template_query(session_id, version).with_only_columns(
        FaceTemplate.id, FaceTemplate.student_id, FaceTemplate.updated_at
    )
    if lock:
        query = query.with_for_update(
            read=True, of=(FaceTemplate, Student, SessionStudent)
        )
    rows = db.execute(query).all()
    if not rows:
        raise ApiProblem(
            409,
            "session_gallery_empty",
            "Belum ada template wajah aktif pada roster sesi.",
        )
    if len(rows) > MAX_TEMPLATES:
        raise ApiProblem(
            409,
            "session_gallery_too_large",
            "Galeri sesi melebihi kapasitas yang dikonfigurasi.",
        )
    if len({row.student_id for row in rows}) < 2:
        raise ApiProblem(
            409,
            "session_gallery_insufficient",
            "Galeri perlu dua identitas. Gunakan presensi manual.",
        )
    digest = hashlib.sha256(f"{session_id}:{version}".encode())
    for row in rows:
        digest.update(
            f"{row.id}:{row.student_id}:{as_utc(row.updated_at).isoformat()}".encode()
        )
    return digest.hexdigest()


def load_gallery(
    db: Session, session_id: UUID, version: str, revision: str
) -> list[dict[str, Any]]:
    if gallery_revision(db, session_id, version) != revision:
        raise ApiProblem(409, "gallery_changed", "Galeri berubah. Ulangi pemindaian.")
    rows = db.scalars(_template_query(session_id, version)).all()
    templates = decrypt_template_rows(rows)
    # Recheck after loading in case a concurrent enrollment changed the revision.
    if gallery_revision(db, session_id, version) != revision:
        raise ApiProblem(409, "gallery_changed", "Galeri berubah. Ulangi pemindaian.")
    return templates


def decrypt_template_rows(rows: Sequence[FaceTemplate]) -> list[dict[str, Any]]:
    keyring = require_face_template_keyring()
    templates: list[dict[str, Any]] = []
    try:
        for row in rows:
            if (
                row.embedding_dimension != 128
                or row.embedding_ciphertext is None
                or row.encryption_key_id is None
            ):
                raise ValueError("Template is incompatible.")
            values = keyring.decrypt(
                row.embedding_ciphertext,
                dimension=row.embedding_dimension,
                key_id=row.encryption_key_id,
                template_id=row.id,
                student_id=row.student_id,
                model_name=row.model_name,
                model_version=row.model_version,
            )
            templates.append(
                {"student_id": str(row.student_id), "values": list(values)}
            )
    except (BiometricCryptographyError, ValueError) as exc:
        raise ApiProblem(
            503,
            "face_template_unavailable",
            "Template tidak dapat diproses dengan aman.",
        ) from exc
    return templates


class InternalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    attempt_id: UUID
    revision: str
    model_version: str
    accepted: bool
    student_id: UUID | None
    confidence: float | None = Field(ge=0, le=1)
    margin: float | None = Field(ge=0, le=1)
    liveness_score: float | None = Field(ge=0, le=1)
    reason: str | None

    @model_validator(mode="after")
    def validate_accepted(self) -> "InternalDecision":
        if self.accepted:
            if any(
                value is None
                for value in (
                    self.student_id,
                    self.confidence,
                    self.margin,
                    self.liveness_score,
                )
            ):
                raise ValueError("Incomplete verified candidate.")
        elif self.student_id is not None:
            raise ValueError("Unverified candidate must not be disclosed.")
        return self


@lru_cache(maxsize=2)
def _client(base_url: str) -> httpx.Client:
    return httpx.Client(
        base_url=base_url,
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(6.0, connect=1.0, pool=0.25),
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
    )


def request_inference(
    *,
    station_id: UUID,
    session_id: UUID,
    attempt_id: UUID,
    revision: str,
    version: str,
    frames: tuple[bytes, ...],
    templates_loader: Callable[[], list[dict[str, Any]]],
) -> InternalDecision:
    base = (
        os.getenv("PRESENSI_AI_SERVICE_BASE_URL", "http://ai-service:8001")
        .strip()
        .rstrip("/")
    )
    metadata: dict[str, Any] = {
        "station_id": str(station_id),
        "session_id": str(session_id),
        "attempt_id": str(attempt_id),
        "revision": revision,
        "model_version": version,
    }
    headers = {
        "Authorization": "Bearer " + shared_secret(),
        "Content-Type": "application/octet-stream",
    }
    try:
        client = _client(base)
        response = client.post(
            "/internal/web-capture/burst",
            content=pack_internal(metadata, frames),
            headers=headers,
        )
        if (
            response.status_code == 409
            and response.json().get("detail") == "gallery_missing"
        ):
            metadata["templates"] = templates_loader()
            response = client.post(
                "/internal/web-capture/burst",
                content=pack_internal(metadata, frames),
                headers=headers,
            )
        if (
            response.status_code == 503
            and response.json().get("detail") == "inference_busy"
        ):
            raise ApiProblem(503, "inference_busy", "AI sedang sibuk. Coba lagi.")
        if response.status_code == 422:
            raise ApiProblem(
                422, "invalid_burst", "Gambar tidak dapat diproses. Ulangi pemindaian."
            )
        if response.status_code != 200:
            raise ApiProblem(
                503,
                "web_ai_unavailable",
                "Server AI belum siap atau sedang tidak tersedia.",
            )
        result = InternalDecision.model_validate(response.json())
        if (
            result.attempt_id != attempt_id
            or result.revision != revision
            or result.model_version != version
        ):
            raise ApiProblem(
                503,
                "web_ai_response_mismatch",
                "Respons AI tidak sesuai dengan permintaan.",
            )
        return result
    except ApiProblem:
        raise
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        # Never echo response body, images, decrypted vectors or service tokens.
        raise ApiProblem(
            503, "web_ai_unavailable", "Server AI tidak dapat menyelesaikan verifikasi."
        ) from exc
