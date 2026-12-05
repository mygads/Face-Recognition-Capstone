from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Literal, cast
from urllib.error import URLError
from urllib.request import urlopen

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from presensi_api.api.errors import OPENAPI_ERROR_RESPONSES
from presensi_api.api.security.dependencies import require_permissions
from presensi_api.api.security.roles import Permission
from presensi_api.api.v1.schemas.system_status import AiReadinessResponse
from presensi_api.browser_capture_service import approved
from presensi_api.db.session import get_db_session
from presensi_api.deployment_profile import deployment_name
from presensi_api.runtime_configuration import configuration_values

router = APIRouter(prefix="/admin/system", tags=["system-status"])
DbSession = Annotated[Session, Depends(get_db_session)]


def _central_sync_error_code(payload: dict[str, object]) -> str | None:
    """Forward the AI service apply error, sanitized for display.

    The central worker rejects unreachable managed combinations (e.g. a
    consensus minimum no burst can reach) while the Core API already
    accepted them at publish time; without this code the admin only sees
    diverging revisions and cannot tell a rejection from a network outage.
    """
    raw_error_code = payload.get("configuration_sync_error_code")
    if (
        not isinstance(raw_error_code, str)
        or not raw_error_code.strip()
        or not raw_error_code.replace("_", "").isalnum()
    ):
        return None
    return raw_error_code.strip()[:64]


def _optional_health_bool(payload: dict[str, object], key: str) -> bool | None:
    value = payload.get(key)
    return value if isinstance(value, bool) else None


@router.get(
    "/ai-readiness",
    response_model=AiReadinessResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Check AI model and inference readiness",
    dependencies=[Depends(require_permissions(Permission.MANAGE_SETTINGS))],
)
def get_ai_readiness(session: DbSession) -> AiReadinessResponse:
    profile = deployment_name()

    yunet_path = os.getenv("PRESENSI_ENROLLMENT_YUNET_MODEL_PATH", "").strip()
    sface_path = os.getenv("PRESENSI_ENROLLMENT_SFACE_MODEL_PATH", "").strip()
    enrollment_model_version = (
        os.getenv("PRESENSI_ENROLLMENT_MODEL_VERSION", "").strip() or None
    )
    enrollment_ready = bool(
        yunet_path
        and sface_path
        and Path(yunet_path).is_file()
        and Path(sface_path).is_file()
    )
    enrollment_revision, _, _ = configuration_values(session, "enrollment")

    if profile == "AI_EDGE":
        return AiReadinessResponse(
            deployment_profile="AI_EDGE",
            enrollment_models_ready=enrollment_ready,
            enrollment_model_version=enrollment_model_version,
            enrollment_quality_revision=enrollment_revision,
            central_ai_status="disabled",
            central_ai_models_ready=None,
            central_ai_model_version=None,
            central_ai_thresholds_configured=None,
            central_ai_recognition_ready=None,
            central_ai_config_desired_revision=None,
            central_ai_config_applied_revision=None,
            central_ai_config_sync_status=None,
            central_ai_config_sync_error_code=None,
        )

    central_revision, _, _ = configuration_values(session, "AI_CENTRAL")

    base_url = (
        os.getenv("PRESENSI_AI_SERVICE_BASE_URL", "http://ai-service:8001")
        .strip()
        .rstrip("/")
    )
    try:
        with urlopen(f"{base_url}/health", timeout=1.5) as response:
            payload = json.loads(response.read(16_384))
        if not isinstance(payload, dict):
            raise ValueError("AI health payload must be an object.")
        model_ready = payload.get("models_ready") is True
        raw_model_version = payload.get("model_version")
        model_version = (
            raw_model_version
            if isinstance(raw_model_version, str) and raw_model_version.strip()
            else None
        )
        thresholds_ready = payload.get("thresholds_configured") is True
        recognition_ready = payload.get("recognition_ready") is True
        raw_applied_revision = payload.get("configuration_revision")
        applied_revision = (
            raw_applied_revision
            if type(raw_applied_revision) is int and raw_applied_revision >= 0
            else None
        )
        raw_sync_status = payload.get("configuration_sync_status")
        if not isinstance(raw_sync_status, str) or raw_sync_status not in {
            "disabled",
            "pending",
            "applied",
            "error",
            "unavailable",
        }:
            raw_sync_status = "unavailable"
        if raw_sync_status == "disabled" and central_revision > 0:
            raw_sync_status = "pending"
        return AiReadinessResponse(
            deployment_profile=profile,
            enrollment_models_ready=enrollment_ready,
            enrollment_model_version=enrollment_model_version,
            enrollment_quality_revision=enrollment_revision,
            central_ai_status="ready" if recognition_ready else "degraded",
            central_ai_models_ready=model_ready,
            central_ai_model_version=model_version,
            central_ai_thresholds_configured=thresholds_ready,
            central_ai_recognition_ready=recognition_ready,
            central_ai_config_desired_revision=central_revision,
            central_ai_config_applied_revision=applied_revision,
            central_ai_config_sync_status=cast(
                Literal["disabled", "pending", "applied", "error", "unavailable"],
                raw_sync_status,
            ),
            central_ai_config_sync_error_code=_central_sync_error_code(payload),
            central_ai_liveness_model_configured=_optional_health_bool(
                payload, "liveness_model_configured"
            ),
            central_ai_liveness_model_available=_optional_health_bool(
                payload, "liveness_model_available"
            ),
            central_ai_liveness_enabled=_optional_health_bool(
                payload, "liveness_enabled"
            ),
            central_ai_liveness_required=_optional_health_bool(
                payload, "liveness_required"
            ),
            central_ai_liveness_threshold_configured=_optional_health_bool(
                payload, "liveness_threshold_configured"
            ),
            web_capture_approved=approved() if profile == "AI_WEB_CENTRAL" else None,
        )
    except (OSError, URLError, TimeoutError, ValueError, json.JSONDecodeError):
        return AiReadinessResponse(
            deployment_profile=profile,
            enrollment_models_ready=enrollment_ready,
            enrollment_model_version=enrollment_model_version,
            enrollment_quality_revision=enrollment_revision,
            central_ai_status="unreachable",
            central_ai_models_ready=None,
            central_ai_model_version=None,
            central_ai_thresholds_configured=None,
            central_ai_recognition_ready=None,
            central_ai_config_desired_revision=central_revision,
            central_ai_config_applied_revision=None,
            central_ai_config_sync_status="unavailable",
            central_ai_config_sync_error_code=None,
            web_capture_approved=approved() if profile == "AI_WEB_CENTRAL" else None,
        )
