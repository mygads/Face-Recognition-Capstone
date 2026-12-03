from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import String, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from presensi_api.api.errors import OPENAPI_ERROR_RESPONSES, ApiProblem
from presensi_api.api.security.dependencies import require_permissions
from presensi_api.api.security.passwords import hash_password
from presensi_api.api.security.roles import AuthenticatedUser, Permission
from presensi_api.api.v1.routers.device_runtime import apply_heartbeat_request
from presensi_api.api.v1.schemas.common import PageResponse, Pagination
from presensi_api.api.v1.schemas.laboratories import (
    DeviceCameraControlRequest,
    DeviceCameraMetrics,
    DeviceCreateRequest,
    DeviceHeartbeatRequest,
    DeviceHeartbeatResponse,
    DeviceLatencySummary,
    DeviceResponse,
    DeviceUpdateRequest,
    LaboratoryCreateRequest,
    LaboratoryDisplayPinRequest,
    LaboratoryResponse,
    LaboratoryUpdateRequest,
)
from presensi_api.db.models import (
    AuditLog,
    BrowserCaptureLease,
    Device,
    KioskScreen,
    Laboratory,
    RecognitionEvent,
)
from presensi_api.db.search import like_contains
from presensi_api.db.session import get_db_session
from presensi_api.deployment_profile import native_profile_allowed
from presensi_api.device_health import (
    device_health_filter,
    device_health_status,
    heartbeat_timeout_seconds,
    queue_saturation_state,
)
from presensi_api.display_notify import (
    notify_display_changed,
    pg_notify_display_changed,
)

router = APIRouter(tags=["laboratories", "devices"])
DbSession = Annotated[Session, Depends(get_db_session)]


def _timestamp(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _laboratory_response(laboratory: Laboratory) -> LaboratoryResponse:
    return LaboratoryResponse(
        id=laboratory.id,
        code=laboratory.code,
        name=laboratory.name,
        location=laboratory.location,
        is_active=laboratory.is_active,
        created_at=_timestamp(laboratory.created_at),
        updated_at=_timestamp(laboratory.updated_at),
        has_display_pin=bool(getattr(laboratory, "display_pin_hash", None)),
    )


def _device_response(
    device: Device, laboratory: Laboratory, *, now: datetime | None = None
) -> DeviceResponse:
    return DeviceResponse(
        device_id=device.id,
        laboratory_id=laboratory.id,
        laboratory_code=laboratory.code,
        laboratory_name=laboratory.name,
        name=device.name,
        device_type=cast(
            Literal["edge_pc", "camera_gateway", "browser_camera"], device.device_type
        ),
        deployment_profile=cast(
            Literal["AI_EDGE", "STB_GATEWAY", "WEB_CAPTURE"], device.deployment_profile
        ),
        app_version=device.app_version,
        model_version=device.model_version,
        camera_status=cast(
            Literal["unknown", "online", "offline", "error", "disabled"],
            device.camera_status,
        ),
        camera_enabled=device.camera_enabled,
        latency_summary=(
            DeviceLatencySummary.model_validate(device.latency_summary)
            if device.latency_summary is not None
            else None
        ),
        camera_metrics=(
            DeviceCameraMetrics.model_validate(device.camera_metrics)
            if device.camera_metrics is not None
            else None
        ),
        pending_events=device.pending_events,
        queue_saturation_state=queue_saturation_state(device, now=now),
        dead_letter_events=device.dead_letter_events,
        queue_updated_at=(
            _timestamp(device.queue_updated_at)
            if device.queue_updated_at is not None
            else None
        ),
        config_applied_revision=device.config_applied_revision,
        config_apply_status=cast(
            Literal["not_configured", "pending", "applied", "error"],
            device.config_apply_status,
        ),
        config_error_code=device.config_error_code,
        health_status=cast(
            Literal["online", "offline", "warning"],
            device_health_status(device, now=now),
        ),
        heartbeat_timeout_seconds=heartbeat_timeout_seconds(),
        is_active=device.is_active,
        last_seen_at=(
            _timestamp(device.last_seen_at) if device.last_seen_at is not None else None
        ),
        created_at=_timestamp(device.created_at),
    )


def _not_found(resource: str) -> ApiProblem:
    return ApiProblem(404, "not_found", f"{resource} was not found.")


def _commit(session: Session, code: str, message: str) -> None:
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise ApiProblem(409, code, message) from exc


@router.get(
    "/laboratories",
    response_model=PageResponse[LaboratoryResponse],
    responses=OPENAPI_ERROR_RESPONSES,
    summary="List laboratories",
    dependencies=[Depends(require_permissions(Permission.LABORATORY_READ))],
)
def list_laboratories(
    session: DbSession,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.LABORATORY_READ))
    ],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    search: Annotated[str | None, Query(max_length=200)] = None,
    is_active: bool | None = None,
) -> PageResponse[LaboratoryResponse]:
    query = select(Laboratory)
    count_query = select(func.count()).select_from(Laboratory)
    filters: list[Any] = []
    from presensi_api.api.security.roles import RoleCode as _RC

    if _RC.ADMIN not in principal.roles and _RC.LABORANT in principal.roles:
        from presensi_api.api.security.scope import laborant_lab_ids as _ll

        _labs = _ll(session, principal.id)
        if _labs:
            filters.append(Laboratory.id.in_(_labs))
        else:
            filters.append(Laboratory.id.is_(None))
    if search and search.strip():
        pattern = like_contains(search)
        filters.append(
            or_(
                Laboratory.code.ilike(pattern, escape="\\"),
                Laboratory.name.ilike(pattern, escape="\\"),
            )
        )
    if is_active is not None:
        filters.append(Laboratory.is_active.is_(is_active))
    if filters:
        query = query.where(*filters)
        count_query = count_query.where(*filters)
    total = session.scalar(count_query) or 0
    laboratories = session.scalars(
        query.order_by(Laboratory.code, Laboratory.id).limit(limit).offset(offset)
    ).all()
    return PageResponse(
        items=[_laboratory_response(row) for row in laboratories],
        pagination=Pagination(total=total, limit=limit, offset=offset),
    )


@router.post(
    "/laboratories",
    response_model=LaboratoryResponse,
    status_code=status.HTTP_201_CREATED,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Create a laboratory",
    dependencies=[Depends(require_permissions(Permission.MANAGE_MASTER_DATA))],
)
def create_laboratory(
    request: LaboratoryCreateRequest, session: DbSession
) -> LaboratoryResponse:
    laboratory = Laboratory(**request.model_dump())
    session.add(laboratory)
    _commit(session, "duplicate_laboratory_code", "Kode laboratorium sudah digunakan.")
    session.refresh(laboratory)
    return _laboratory_response(laboratory)


@router.get(
    "/laboratories/{laboratory_id}",
    response_model=LaboratoryResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Get laboratory details",
    dependencies=[Depends(require_permissions(Permission.LABORATORY_READ))],
)
def get_laboratory(
    laboratory_id: UUID,
    session: DbSession,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.LABORATORY_READ))
    ],
) -> LaboratoryResponse:
    from presensi_api.api.security.roles import RoleCode as _RC

    laboratory = session.get(Laboratory, laboratory_id)
    if laboratory is None:
        raise _not_found("Laboratory")
    if _RC.ADMIN not in principal.roles and _RC.LABORANT in principal.roles:
        from presensi_api.api.security.scope import laborant_lab_ids as _ll

        if laboratory_id not in _ll(session, principal.id):
            raise _not_found("Laboratory")
    return _laboratory_response(laboratory)


@router.patch(
    "/laboratories/{laboratory_id}",
    response_model=LaboratoryResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Update or deactivate a laboratory",
    dependencies=[Depends(require_permissions(Permission.MANAGE_MASTER_DATA))],
)
def update_laboratory(
    laboratory_id: UUID, request: LaboratoryUpdateRequest, session: DbSession
) -> LaboratoryResponse:
    laboratory = session.get(Laboratory, laboratory_id)
    if laboratory is None:
        raise _not_found("Laboratory")
    for key, value in request.model_dump(exclude_unset=True).items():
        setattr(laboratory, key, value)
    _commit(session, "duplicate_laboratory_code", "Kode laboratorium sudah digunakan.")
    session.refresh(laboratory)
    return _laboratory_response(laboratory)


@router.get(
    "/devices",
    response_model=PageResponse[DeviceResponse],
    responses=OPENAPI_ERROR_RESPONSES,
    summary="List devices",
    dependencies=[Depends(require_permissions(Permission.DEVICE_OPERATE))],
)
def list_devices(
    session: DbSession,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.DEVICE_OPERATE))
    ],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    search: Annotated[str | None, Query(max_length=200)] = None,
    laboratory_id: UUID | None = None,
    deployment_profile: Literal["AI_EDGE", "STB_GATEWAY", "WEB_CAPTURE"] | None = None,
    is_active: bool | None = None,
    health_status: Literal["online", "offline", "warning"] | None = None,
) -> PageResponse[DeviceResponse]:
    query = select(Device, Laboratory).join(
        Laboratory, Device.laboratory_id == Laboratory.id
    )
    count_query = (
        select(func.count())
        .select_from(Device)
        .join(Laboratory, Device.laboratory_id == Laboratory.id)
    )
    filters: list[Any] = []
    from presensi_api.api.security.roles import RoleCode as _RC2

    if _RC2.ADMIN not in principal.roles and _RC2.LABORANT in principal.roles:
        from presensi_api.api.security.scope import laborant_lab_ids as _ll2

        _labs2 = _ll2(session, principal.id)
        if _labs2:
            filters.append(Device.laboratory_id.in_(_labs2))
        else:
            filters.append(Device.laboratory_id.is_(None))
    now = datetime.now(UTC)
    if search and search.strip():
        pattern = like_contains(search)
        filters.append(
            or_(
                Device.name.ilike(pattern, escape="\\"),
                Device.id.cast(String).ilike(pattern, escape="\\"),
                Laboratory.code.ilike(pattern, escape="\\"),
                Laboratory.name.ilike(pattern, escape="\\"),
            )
        )
    if laboratory_id is not None:
        filters.append(Device.laboratory_id == laboratory_id)
    if deployment_profile is not None:
        filters.append(Device.deployment_profile == deployment_profile)
    if is_active is not None:
        filters.append(Device.is_active.is_(is_active))
    if health_status is not None:
        filters.append(device_health_filter(health_status, now=now))
    if filters:
        query = query.where(*filters)
        count_query = count_query.where(*filters)
    total = session.scalar(count_query) or 0
    rows = session.execute(
        query.order_by(Laboratory.code, Device.name, Device.id)
        .limit(limit)
        .offset(offset)
    ).all()
    devices = [
        _device_response(device, laboratory, now=now) for device, laboratory in rows
    ]
    return PageResponse(
        items=devices,
        pagination=Pagination(total=total, limit=limit, offset=offset),
    )


@router.post(
    "/devices",
    response_model=DeviceResponse,
    status_code=status.HTTP_201_CREATED,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Register a device",
)
def create_device(
    request: DeviceCreateRequest,
    session: DbSession,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.MANAGE_MASTER_DATA))
    ],
) -> DeviceResponse:
    laboratory = session.get(Laboratory, request.laboratory_id)
    if laboratory is None:
        raise _not_found("Laboratory")
    if not laboratory.is_active:
        raise ApiProblem(409, "laboratory_inactive", "Laboratorium sedang nonaktif.")
    if not native_profile_allowed(request.deployment_profile):
        raise ApiProblem(409, "profile_inactive", "Profil perangkat tidak aktif.")
    device = Device(**request.model_dump())
    session.add(device)
    session.flush()
    session.add(
        AuditLog(
            actor_user_id=principal.id,
            action="device.laboratory_assigned",
            entity_type="device",
            entity_id=device.id,
            before_state=None,
            after_state={"laboratory_id": str(device.laboratory_id)},
        )
    )
    _commit(session, "duplicate_device", "Perangkat tidak dapat didaftarkan.")
    session.refresh(device)
    return _device_response(device, laboratory)


@router.patch(
    "/devices/{device_id}",
    response_model=DeviceResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Update device registry or laboratory assignment",
)
def update_device(
    device_id: UUID,
    request: DeviceUpdateRequest,
    session: DbSession,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.MANAGE_MASTER_DATA))
    ],
) -> DeviceResponse:
    device = session.get(Device, device_id)
    if device is None:
        raise _not_found("Device")
    values = request.model_dump(exclude_unset=True)
    if (
        device.deployment_profile == "WEB_CAPTURE"
        and values.get("laboratory_id", device.laboratory_id) != device.laboratory_id
    ):
        raise ApiProblem(
            409,
            "browser_station_fixed",
            "Laboratorium stasiun browser terikat pada sesi operator.",
        )
    new_laboratory = session.get(
        Laboratory,
        values["laboratory_id"] if "laboratory_id" in values else device.laboratory_id,
    )
    if new_laboratory is None:
        raise _not_found("Laboratory")
    if "laboratory_id" in values and not new_laboratory.is_active:
        raise ApiProblem(409, "laboratory_inactive", "Laboratorium sedang nonaktif.")
    new_profile = values.get("deployment_profile", device.deployment_profile)
    expected_profile = {
        "edge_pc": "AI_EDGE",
        "camera_gateway": "STB_GATEWAY",
        "browser_camera": "WEB_CAPTURE",
    }[device.device_type]
    if new_profile != expected_profile:
        raise ApiProblem(
            422,
            "deployment_profile_mismatch",
            "Profil deployment harus sesuai dengan tipe perangkat.",
        )
    previous_laboratory_id = device.laboratory_id
    previous_is_active = device.is_active
    for key, value in values.items():
        setattr(device, key, value)
    moved_labs: tuple[UUID, ...] = ()
    if device.laboratory_id != previous_laboratory_id:
        moved_labs = (previous_laboratory_id, device.laboratory_id)
        session.add(
            AuditLog(
                actor_user_id=principal.id,
                action="device.laboratory_assigned",
                entity_type="device",
                entity_id=device.id,
                before_state={"laboratory_id": str(previous_laboratory_id)},
                after_state={"laboratory_id": str(device.laboratory_id)},
            )
        )
    if device.is_active != previous_is_active:
        if not device.is_active:
            device.credential_hash = None
            device.credential_expires_at = None
            device.previous_credential_hash = None
            device.previous_credential_expires_at = None
            device.camera_status = "offline"
        session.add(
            AuditLog(
                actor_user_id=principal.id,
                action="device.reactivated"
                if device.is_active
                else "device.deactivated",
                entity_type="device",
                entity_id=device.id,
                before_state={"is_active": previous_is_active},
                after_state={
                    "is_active": device.is_active,
                    "credential_revoked": True,
                    "new_credential_required": device.is_active,
                },
            )
        )
    for laboratory_id in moved_labs:
        pg_notify_display_changed(session, laboratory_id)
    _commit(session, "device_update_conflict", "Perangkat tidak dapat diperbarui.")
    for laboratory_id in moved_labs:
        notify_display_changed(laboratory_id)
    session.refresh(device)
    return _device_response(device, new_laboratory)


@router.put(
    "/devices/{device_id}/camera-control",
    response_model=DeviceResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Enable or pause a device camera without deactivating the device",
)
def set_device_camera_enabled(
    device_id: UUID,
    request: DeviceCameraControlRequest,
    session: DbSession,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.MANAGE_SETTINGS))
    ],
) -> DeviceResponse:
    device = session.get(Device, device_id)
    if device is None or not device.is_active:
        raise _not_found("Active device")
    before = device.camera_enabled
    if before != request.enabled:
        device.camera_enabled = request.enabled
        session.add(
            AuditLog(
                actor_user_id=principal.id,
                action=(
                    "device.camera_enabled"
                    if request.enabled
                    else "device.camera_disabled"
                ),
                entity_type="device",
                entity_id=device.id,
                before_state={"camera_enabled": before},
                after_state={"camera_enabled": request.enabled},
            )
        )
        session.commit()
        session.refresh(device)
    laboratory = session.get(Laboratory, device.laboratory_id)
    if laboratory is None:
        raise _not_found("Laboratory")
    return _device_response(device, laboratory)


@router.delete(
    "/devices/{device_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Deactivate a device and revoke its credentials",
)
def deactivate_device(
    device_id: UUID,
    session: DbSession,
    principal: Annotated[
        AuthenticatedUser, Depends(require_permissions(Permission.MANAGE_MASTER_DATA))
    ],
    permanent: bool = Query(default=False),
) -> None:
    device = session.get(Device, device_id)
    if device is None:
        raise _not_found("Device")
    if permanent:
        if device.is_active:
            raise ApiProblem(
                409,
                "device_must_be_inactive",
                "Nonaktifkan perangkat terlebih dahulu sebelum menghapus permanen.",
            )
        has_recognition_history = bool(
            session.scalar(
                select(func.count())
                .select_from(RecognitionEvent)
                .where(RecognitionEvent.device_id == device.id)
            )
        )
        has_registered_screen = bool(
            session.scalar(
                select(func.count())
                .select_from(KioskScreen)
                .where(KioskScreen.device_id == device.id)
            )
        )
        has_capture_history = (
            session.scalar(
                select(BrowserCaptureLease.id)
                .where(BrowserCaptureLease.device_id == device.id)
                .limit(1)
            )
            is not None
        )
        if has_recognition_history or has_registered_screen or has_capture_history:
            raise ApiProblem(
                409,
                "device_has_history",
                "Perangkat memiliki riwayat pengenalan, izin kamera, atau layar kiosk. "
                "Perangkat tetap nonaktif agar riwayat dan relasinya terjaga.",
            )
        session.add(
            AuditLog(
                actor_user_id=principal.id,
                action="device.permanently_deleted",
                entity_type="device",
                entity_id=device.id,
                before_state={
                    "name": device.name,
                    "laboratory_id": str(device.laboratory_id),
                    "is_active": False,
                },
            )
        )
        session.delete(device)
        session.commit()
        return
    if device.is_active:
        session.add(
            AuditLog(
                actor_user_id=principal.id,
                action="device.deactivated",
                entity_type="device",
                entity_id=device.id,
                before_state={
                    "is_active": True,
                    "laboratory_id": str(device.laboratory_id),
                    "deployment_profile": device.deployment_profile,
                },
                after_state={
                    "is_active": False,
                    "credential_revoked": True,
                },
            )
        )
    device.is_active = False
    device.credential_hash = None
    device.credential_expires_at = None
    device.previous_credential_hash = None
    device.previous_credential_expires_at = None
    device.camera_status = "offline"
    session.commit()


@router.post(
    "/devices/{device_id}/heartbeat",
    response_model=DeviceHeartbeatResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Record a device heartbeat",
    dependencies=[Depends(require_permissions(Permission.DEVICE_OPERATE))],
)
def device_heartbeat(
    device_id: UUID,
    session: DbSession,
    request: DeviceHeartbeatRequest | None = None,
) -> DeviceHeartbeatResponse:
    device = session.get(Device, device_id)
    if device is None:
        raise _not_found("Device")
    if not device.is_active:
        raise ApiProblem(409, "device_inactive", "Perangkat sedang nonaktif.")
    if (
        request is not None
        and request.deployment_profile is not None
        and request.deployment_profile != device.deployment_profile
    ):
        raise ApiProblem(
            409,
            "deployment_profile_mismatch",
            "Profil heartbeat tidak sesuai dengan registry perangkat.",
        )
    now = datetime.now(UTC)
    device.last_seen_at = now
    if request is not None:
        apply_heartbeat_request(device, request, now=now)
    session.commit()
    return DeviceHeartbeatResponse(device_id=device.id, last_seen_at=now)


@router.post(
    "/laboratories/{laboratory_id}/display-pin",
    response_model=LaboratoryResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Set display PIN for public fullscreen view",
    dependencies=[Depends(require_permissions(Permission.MANAGE_MASTER_DATA))],
)
def set_laboratory_display_pin(
    laboratory_id: UUID, request: LaboratoryDisplayPinRequest, session: DbSession
) -> LaboratoryResponse:
    laboratory = session.get(Laboratory, laboratory_id)
    if laboratory is None:
        raise _not_found("Laboratory")
    pin = request.pin.strip()
    if len(pin) < 4:
        raise ApiProblem(422, "invalid_pin", "PIN minimal 4 karakter.")
    laboratory.display_pin_hash = hash_password(pin)
    laboratory.display_pin_updated_at = datetime.now(UTC)
    session.add(
        AuditLog(
            action="laboratory.display_pin_set",
            entity_type="laboratory",
            entity_id=laboratory.id,
            after_state={"has_display_pin": True},
        )
    )
    session.commit()
    session.refresh(laboratory)
    return _laboratory_response(laboratory)


@router.delete(
    "/laboratories/{laboratory_id}/display-pin",
    response_model=LaboratoryResponse,
    responses=OPENAPI_ERROR_RESPONSES,
    summary="Remove display PIN and revoke public lab display sessions",
    dependencies=[Depends(require_permissions(Permission.MANAGE_MASTER_DATA))],
)
def remove_laboratory_display_pin(
    laboratory_id: UUID, session: DbSession
) -> LaboratoryResponse:
    laboratory = session.get(Laboratory, laboratory_id)
    if laboratory is None:
        raise _not_found("Laboratory")
    had_pin = bool(laboratory.display_pin_hash)
    laboratory.display_pin_hash = None
    laboratory.display_pin_updated_at = None
    laboratory.display_pin_fail_count = 0
    laboratory.display_pin_locked_until = None
    session.add(
        AuditLog(
            action="laboratory.display_pin_removed",
            entity_type="laboratory",
            entity_id=laboratory.id,
            before_state={"has_display_pin": had_pin},
            after_state={"has_display_pin": False},
        )
    )
    pg_notify_display_changed(session, laboratory.id)
    session.commit()
    notify_display_changed(laboratory.id)
    session.refresh(laboratory)
    return _laboratory_response(laboratory)


@router.get(
    "/laboratories/{laboratory_id}/laborant-assignments",
    responses=OPENAPI_ERROR_RESPONSES,
    summary="List laborants assigned to a laboratory",
    dependencies=[Depends(require_permissions(Permission.MANAGE_ACCOUNTS))],
)
def list_lab_laborants(laboratory_id: UUID, session: DbSession) -> dict[str, object]:
    from presensi_api.db.models import LaborantLabAssignment, User

    rows = session.scalars(
        select(LaborantLabAssignment).where(
            LaborantLabAssignment.laboratory_id == laboratory_id
        )
    ).all()
    items = []
    for row in rows:
        user = session.get(User, row.user_id)
        items.append(
            {
                "user_id": str(row.user_id),
                "full_name": user.full_name if user else None,
                "email": user.email if user else None,
            }
        )
    return {"items": items}
