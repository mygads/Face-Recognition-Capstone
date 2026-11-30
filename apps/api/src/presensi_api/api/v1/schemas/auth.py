from datetime import date
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, Field, field_validator, model_validator

from presensi_api.api.v1.schemas.common import ApiSchema


class TokenResponse(ApiSchema):
    access_token: str
    token_type: str = "bearer"
    expires_in_seconds: int = Field(gt=0)
    password_change_required: bool = False


class CurrentUserResponse(ApiSchema):
    id: UUID
    email: str
    full_name: str
    roles: list[str]
    must_change_password: bool
    permissions: list[str] = []


class PasswordChangeRequest(ApiSchema):
    model_config = ConfigDict(str_strip_whitespace=False)

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)

    @field_validator("current_password", "new_password")
    @classmethod
    def reject_whitespace_only(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Password cannot contain only whitespace.")
        return value


class PasswordChangeResponse(ApiSchema):
    password_changed: bool
    sign_in_again: bool


class AccountResponse(ApiSchema):
    id: UUID
    email: str
    full_name: str
    roles: list[str]
    is_active: bool
    created_at: AwareDatetime


class StaffAccountCreateRequest(ApiSchema):
    full_name: str = Field(min_length=2, max_length=200)
    email: str = Field(min_length=6, max_length=320)
    role: Literal["TEACHER", "LABORANT"]
    password: str = Field(min_length=8, max_length=200)

    @field_validator("email")
    @classmethod
    def normalize_and_validate_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        local_part, separator, domain = normalized.partition("@")
        if (
            not separator
            or not local_part
            or not domain
            or any(character.isspace() for character in normalized)
            or "." not in domain
            or domain.startswith(".")
            or domain.endswith(".")
        ):
            raise ValueError("Masukkan alamat email yang valid.")
        return normalized

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if len(value.strip()) < 8:
            raise ValueError("Kata sandi minimal 8 karakter.")
        if any(character.isspace() for character in value):
            raise ValueError("Kata sandi tidak boleh mengandung spasi.")
        return value


class StaffAccountCreatedResponse(ApiSchema):
    id: UUID
    email: str
    full_name: str
    role: Literal["TEACHER", "LABORANT"]
    is_active: bool
    must_change_password: bool


class AccountDetailResponse(ApiSchema):
    id: UUID
    email: str
    full_name: str
    is_active: bool
    roles: list[str]
    opening_mode: str | None = None
    extra_permissions: list[str] = []
    created_at: AwareDatetime


class StaffAccountUpdateRequest(ApiSchema):
    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    is_active: bool | None = None
    opening_mode: Literal["manual", "automatic"] | None = None
    role: Literal["TEACHER", "LABORANT"] | None = None
    deactivation_reason: str | None = Field(default=None, max_length=500)


class StaffPasswordResetResponse(ApiSchema):
    id: UUID
    email: str
    must_change_password: bool
    temporary_password: str


class StaffPasswordSetRequest(ApiSchema):
    new_password: str = Field(min_length=8, max_length=200)

    @field_validator("new_password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if len(value.strip()) < 8:
            raise ValueError("Kata sandi minimal 8 karakter.")
        if any(character.isspace() for character in value):
            raise ValueError("Kata sandi tidak boleh mengandung spasi.")
        return value


class StaffPasswordSetResponse(ApiSchema):
    id: UUID
    email: str
    must_change_password: bool


class PermissionGrantRequest(ApiSchema):
    permission: str = Field(min_length=2, max_length=64)


class PermissionGrantListResponse(ApiSchema):
    base_permissions: list[str]
    extra_permissions: list[str]
    grantable: list[str]


class LaborantAssignmentRequest(ApiSchema):
    laboratory_id: UUID


class TeacherAssignmentRequest(ApiSchema):
    class_id: UUID
    starts_on: date | None = None
    ends_on: date | None = None
    is_substitute: bool = False

    @model_validator(mode="after")
    def validate_period(self) -> Self:
        if (
            self.starts_on is not None
            and self.ends_on is not None
            and self.ends_on < self.starts_on
        ):
            raise ValueError(
                "Tanggal akhir penugasan tidak boleh sebelum tanggal mulai."
            )
        return self


class ClassLaboratoryRequest(ApiSchema):
    class_id: UUID
    laboratory_id: UUID
