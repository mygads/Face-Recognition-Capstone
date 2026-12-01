from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import ColumnElement, and_, func, not_

from presensi_api.api.v1.schemas.common import QueueSaturationState
from presensi_api.db.models import Device

DEFAULT_QUEUE_WARNING_DEPTH = 50
MAX_QUEUE_WARNING_DEPTH = 100_000


def queue_warning_depth() -> int:
    raw = os.getenv("PRESENSI_DEVICE_QUEUE_WARNING_DEPTH", "50")
    try:
        configured = int(raw)
    except ValueError:
        return DEFAULT_QUEUE_WARNING_DEPTH
    return min(max(configured, 1), MAX_QUEUE_WARNING_DEPTH)


def heartbeat_timeout_seconds() -> int:
    raw = os.getenv(
        "PRESENSI_DEVICE_HEARTBEAT_TIMEOUT_SECONDS",
        os.getenv("DEVICE_ONLINE_THRESHOLD_SECONDS", "60"),
    )
    try:
        configured = int(raw)
    except ValueError:
        return 60
    return min(max(configured, 5), 3600)


def has_recent_heartbeat(device: Device, *, now: datetime | None = None) -> bool:
    if not device.is_active or device.last_seen_at is None:
        return False
    current = now or datetime.now(UTC)
    last_seen = device.last_seen_at
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=UTC)
    return current - last_seen <= timedelta(seconds=heartbeat_timeout_seconds())


def queue_saturation_state(
    device: Device, *, now: datetime | None = None
) -> QueueSaturationState:
    saturated = device.queue_is_saturated
    sampled_at = device.queue_updated_at
    if saturated is None or sampled_at is None:
        return "unknown"
    if sampled_at.tzinfo is None:
        sampled_at = sampled_at.replace(tzinfo=UTC)
    cutoff = (now or datetime.now(UTC)) - timedelta(seconds=heartbeat_timeout_seconds())
    if sampled_at < cutoff:
        return "stale"
    return "full" if saturated else "available"


def device_health_status(device: Device, *, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    if not has_recent_heartbeat(device, now=now):
        return "offline"
    if queue_saturation_state(device, now=now) == "full":
        return "warning"
    if not device.camera_enabled:
        return "warning"
    pending = getattr(device, "pending_events", None)
    dead_letter = getattr(device, "dead_letter_events", None)
    if isinstance(dead_letter, int) and dead_letter > 0:
        return "warning"
    if isinstance(pending, int) and pending >= queue_warning_depth():
        return "warning"
    return "online" if device.camera_status == "online" else "warning"


def device_health_filter(
    status: Literal["online", "offline", "warning"], *, now: datetime
) -> ColumnElement[bool]:
    """SQL counterpart of device_health_status, for filtered pages and counts."""
    recent = and_(
        Device.is_active.is_(True),
        Device.last_seen_at.is_not(None),
        Device.last_seen_at >= now - timedelta(seconds=heartbeat_timeout_seconds()),
    )
    if status == "offline":
        return not_(recent)

    recent_full = and_(
        Device.queue_is_saturated.is_(True),
        Device.queue_updated_at.is_not(None),
        Device.queue_updated_at >= now - timedelta(seconds=heartbeat_timeout_seconds()),
    )
    camera_and_queue_ok = and_(
        not_(recent_full),
        Device.camera_enabled.is_(True),
        Device.camera_status == "online",
        func.coalesce(Device.dead_letter_events, 0) <= 0,
        func.coalesce(Device.pending_events, 0) < queue_warning_depth(),
    )
    return and_(
        recent, camera_and_queue_ok if status == "online" else not_(camera_and_queue_ok)
    )
