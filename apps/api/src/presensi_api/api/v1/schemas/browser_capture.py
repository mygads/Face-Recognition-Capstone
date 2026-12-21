from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from presensi_api.api.v1.schemas.common import ApiSchema


class BrowserCaptureCapabilities(ApiSchema):
    deployment_profile: Literal["AI_EDGE", "AI_CENTRAL", "AI_WEB_CENTRAL"]
    enabled: bool
    identity_preview_enabled: bool = False
    consent_required: bool = True
    max_frames: int = 5
    lease_seconds: int = 300


class BrowserCaptureLeaseRequest(ApiSchema):
    session_id: UUID
    supervised: Literal[True]


class BrowserCaptureLeaseResponse(ApiSchema):
    id: UUID
    station_id: UUID
    session_id: UUID
    expires_at: AwareDatetime
    frames_per_attempt: int = 5


class BrowserCaptureReceipt(ApiSchema):
    attempt_id: UUID
    outcome: Literal[
        "checking",
        "recorded",
        "already_recorded",
        "retry",
        "busy",
        "unavailable",
        "session_closed",
    ]
    reason: str | None = None
    student_name: str | None = None
    student_number: str | None = None
    attendance_at: AwareDatetime | None = None
    status: Literal["present", "late"] | None = None


class BrowserIdentityPreviewResponse(ApiSchema):
    outcome: Literal["verified", "retry", "busy"]
    reason: str | None = None
    student_name: str | None = None
    student_number: str | None = None
    class_names: list[str] = Field(default_factory=list)
