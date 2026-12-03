from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote
from uuid import UUID

import httpx

from presensi_edge_agent.config import ApiSettings
from recognition_core.opencv_models import SFaceModel

_HTTP_DATE = re.compile(
    r"(?:[A-Za-z]{3}, \d{2} [A-Za-z]{3} \d{4} \d{2}:\d{2}:\d{2} GMT"
    r"|[A-Za-z]{6,9}, \d{2}-[A-Za-z]{3}-\d{2} \d{2}:\d{2}:\d{2} GMT"
    r"|[A-Za-z]{3} [A-Za-z]{3} (?: \d|\d{2}) \d{2}:\d{2}:\d{2} \d{4})",
    re.ASCII,
)


def _retry_after_seconds(value: str, *, now: datetime | None = None) -> float | None:
    """Parse one HTTP Retry-After without letting bad responses delay the queue."""
    value = value.strip()
    if not value or len(value) > 128:
        return None
    if value.isascii() and value.isdecimal():
        return float(value)
    if not _HTTP_DATE.fullmatch(value):
        return None
    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.utcoffset() is None:
            retry_at = retry_at.replace(tzinfo=UTC)  # HTTP dates without zone use GMT.
        return max(0.0, (retry_at - (now or datetime.now(UTC))).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


class ApiCallError(RuntimeError):
    """Transport failure without request, response body, or credential content."""

    def __init__(
        self,
        status_code: int | None,
        *,
        retryable: bool,
        acknowledgement_uncertain: bool = False,
        retry_after_seconds: float | None = None,
    ) -> None:
        self.status_code = status_code
        self.retryable = retryable
        self.acknowledgement_uncertain = acknowledgement_uncertain
        self.retry_after_seconds = retry_after_seconds
        label = "network error" if status_code is None else f"HTTP {status_code}"
        super().__init__(label)

    def retry_outbox(self, last_error_status: int | None) -> bool:
        # The recognition endpoint is idempotent. Replay once if an otherwise
        # successful response did not prove delivery (e.g. a maintenance
        # response from a proxy). Two consecutive invalid acknowledgements
        # are quarantined rather than blocking every later row indefinitely.
        return self.retryable or (
            self.acknowledgement_uncertain
            and (last_error_status is None or not 100 <= last_error_status < 400)
        )


@dataclass(frozen=True, slots=True)
class ApiHealth:
    reachable: bool
    status_code: int | None


class GalleryNotModified(RuntimeError):
    """The session gallery has not changed since the known version."""


class CoreApiClient:
    def __init__(
        self,
        settings: ApiSettings,
        device_id: UUID,
        token_provider: Callable[[], str | None],
        *,
        session_cache_path: str | None = None,
        heartbeat_metadata: dict[str, object] | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.device_id = device_id
        self._token_provider = token_provider
        self._cache_path = session_cache_path or settings.cache_path
        self._heartbeat_metadata = heartbeat_metadata or {}
        self._last_heartbeat_expiry: datetime | None = None
        self._queue_saturation_supported = False
        self._camera_status_provider: Callable[[], str] | None = None
        self._camera_metrics_provider: Callable[[], dict[str, object]] | None = None
        self._latency_summary_provider: Callable[[], dict[str, float] | None] | None = (
            None
        )
        self._queue_status_provider: Callable[[], dict[str, object] | None] | None = (
            None
        )
        self._gallery_version_provider: Callable[[], str | None] | None = None
        self._client = client or httpx.Client(
            base_url=settings.base_url,
            timeout=settings.timeout_seconds,
            follow_redirects=False,
        )
        self._owns_client = client is None
        self._can_rotate_credential = (
            settings.token_file is not None
            and not os.environ.get("PRESENSI_EDGE_API_TOKEN", "").strip()
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, object] | None = None,
        authenticated: bool = True,
        honor_retry_after: bool = False,
        operator_token: str | None = None,
    ) -> httpx.Response:
        headers: dict[str, str] = {}
        if authenticated:
            token = self._token_provider()
            if not token:
                raise ApiCallError(401, retryable=True)
            headers["Authorization"] = f"Bearer {token}"
            headers["X-Device-ID"] = str(self.device_id)
        if operator_token is not None:
            headers["X-Presensi-Operator-Token"] = operator_token
        try:
            response = self._client.request(
                method,
                path,
                json=payload,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            raise ApiCallError(None, retryable=True) from exc
        except httpx.RequestError as exc:
            raise ApiCallError(None, retryable=True) from exc
        if response.status_code >= 400:
            status_code = response.status_code
            # 401/403 mean the device credential is rejected: retrying with the
            # same token loops forever, so surface it for re-enrollment instead.
            retryable = status_code in {408, 425, 429} or status_code >= 500
            hint = None
            if honor_retry_after and status_code in {429, 503}:
                values = response.headers.get_list("Retry-After")
                if len(values) == 1:
                    hint = _retry_after_seconds(values[0])
            raise ApiCallError(
                status_code, retryable=retryable, retry_after_seconds=hint
            )
        return response

    def health(self) -> ApiHealth:
        try:
            response = self._request("GET", "/api/v1/health", authenticated=False)
        except ApiCallError as exc:
            return ApiHealth(reachable=False, status_code=exc.status_code)

        # Probe the versioned Core route served by the web proxy. A redirect
        # or HTTP 200 from an unrelated fallback page is not process readiness.
        status_code = response.status_code
        content_type = response.headers.get("Content-Type", "").partition(";")[0]
        if status_code != 200 or content_type.strip().lower() != "application/json":
            return ApiHealth(reachable=False, status_code=status_code)
        try:
            payload = response.json()
        except ValueError:
            return ApiHealth(reachable=False, status_code=status_code)
        return ApiHealth(
            reachable=isinstance(payload, dict) and payload.get("status") == "ok",
            status_code=status_code,
        )

    def heartbeat(self) -> None:
        payload = dict(self._heartbeat_metadata)
        if self._camera_status_provider is not None:
            payload["camera_status"] = self._camera_status_provider()
        if self._camera_metrics_provider is not None:
            payload["camera_metrics"] = self._camera_metrics_provider()
        if self._latency_summary_provider is not None:
            payload["latency_summary"] = self._latency_summary_provider()
        if self._queue_status_provider is not None:
            queue_status = self._queue_status_provider()
            if queue_status is None:
                payload.pop("queue_status", None)
            else:
                payload["queue_status"] = queue_status
        # Old Core accepts the known counts, but rejects extra queue fields.
        # Send saturation only after an authenticated ACK has advertised support.
        wire_queue_status = payload.get("queue_status")
        if isinstance(wire_queue_status, dict) and not self._queue_saturation_supported:
            payload["queue_status"] = {
                key: value
                for key, value in wire_queue_status.items()
                if key != "is_saturated"
            }
        # A rollout/rollback or invalid ACK invalidates the negotiation. The next
        # scheduled heartbeat uses the legacy payload, rather than retrying a
        # heartbeat whose result might be uncertain.
        self._queue_saturation_supported = False
        response = self._request(
            "POST",
            f"/api/v1/devices/{self.device_id}/device-heartbeat",
            payload=payload or None,
        )
        expiry: datetime | None = None
        try:
            response_payload = response.json()
            self._queue_saturation_supported = (
                response.status_code == 200
                and isinstance(response_payload, dict)
                and response_payload.get("queue_saturation_supported") is True
            )
            raw_expiry = (
                response_payload.get("credential_expires_at")
                if isinstance(response_payload, dict)
                else None
            )
            if isinstance(raw_expiry, str):
                parsed = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
                if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                    expiry = parsed.astimezone(UTC)
        except (ValueError, TypeError):
            expiry = None
        self._last_heartbeat_expiry = expiry
        # Renew automatically while the current device credential is still valid.
        # The previous credential remains accepted briefly if writing the new file
        # succeeds but a retry is needed.
        if (
            self._can_rotate_credential
            and expiry is not None
            and expiry <= datetime.now(UTC) + timedelta(days=7)
        ):
            response = self._request(
                "POST", f"/api/v1/devices/{self.device_id}/credentials/renew"
            )
            self._persist_rotated_credential(response.json())

    def set_camera_status_provider(self, provider: Callable[[], str]) -> None:
        self._camera_status_provider = provider

    def set_camera_metrics_provider(
        self, provider: Callable[[], dict[str, object]]
    ) -> None:
        self._camera_metrics_provider = provider

    def set_latency_summary_provider(
        self, provider: Callable[[], dict[str, float] | None]
    ) -> None:
        self._latency_summary_provider = provider

    def set_queue_status_provider(
        self, provider: Callable[[], dict[str, object] | None]
    ) -> None:
        self._queue_status_provider = provider

    def set_gallery_version_provider(self, provider: Callable[[], str | None]) -> None:
        self._gallery_version_provider = provider

    def fetch_active_session_cache(self) -> dict[str, Any]:
        version = str(self._heartbeat_metadata.get("model_version", ""))
        path = self._cache_path.format(
            device_id=self.device_id,
            model_name=SFaceModel.model_name,
            model_version=version,
        )
        if "model_name=" not in path or "model_version=" not in path:
            separator = "&" if "?" in path else "?"
            path = (
                f"{path}{separator}model_name=opencv-zoo-sface&model_version={version}"
            )
        if self._gallery_version_provider is not None:
            known = self._gallery_version_provider()
            if known:
                separator = "&" if "?" in path else "?"
                encoded = quote(known, safe="")
                path = f"{path}{separator}known_generated_at={encoded}"
        response = self._request("GET", path)
        if response.status_code == 304:
            raise GalleryNotModified(
                "The session gallery has not changed since the known version."
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiCallError(response.status_code, retryable=False) from exc
        if not isinstance(payload, dict):
            raise ApiCallError(response.status_code, retryable=False)
        return payload

    def fetch_preview_gallery(self) -> dict[str, Any]:
        version = str(self._heartbeat_metadata.get("model_version", ""))
        response = self._request(
            "GET",
            f"/api/v1/devices/{self.device_id}/preview-gallery"
            f"?model_name=opencv-zoo-sface&model_version={version}",
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiCallError(response.status_code, retryable=False) from exc
        if not isinstance(payload, dict):
            raise ApiCallError(response.status_code, retryable=False)
        return cast(dict[str, Any], payload)

    def fetch_identity_preview_gallery(
        self, operator_token: str, *, access_only: bool = False
    ) -> dict[str, Any]:
        version = quote(str(self._heartbeat_metadata.get("model_version", "")), safe="")
        response = self._request(
            "GET",
            f"/api/v1/devices/{self.device_id}/identity-preview-gallery"
            f"?model_name=opencv-zoo-sface&model_version={version}"
            f"&access_only={'true' if access_only else 'false'}",
            operator_token=operator_token,
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiCallError(response.status_code, retryable=False) from exc
        if not isinstance(payload, dict):
            raise ApiCallError(response.status_code, retryable=False)
        return cast(dict[str, Any], payload)

    def authorize_identity_preview(self, operator_token: str) -> bool:
        try:
            payload = self.fetch_identity_preview_gallery(
                operator_token, access_only=True
            )
            return (
                payload.get("device_id") == str(self.device_id)
                and payload.get("roster") == []
            )
        except ApiCallError:
            return False

    def discover_active_sessions(self) -> list[dict[str, Any]]:
        response = self._request(
            "GET", f"/api/v1/devices/{self.device_id}/active-sessions"
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiCallError(response.status_code, retryable=False) from exc
        if not isinstance(payload, list) or not all(
            isinstance(item, dict) for item in payload
        ):
            raise ApiCallError(response.status_code, retryable=False)
        return cast(list[dict[str, Any]], payload)

    def submit_recognition_event(self, payload: dict[str, object]) -> dict[str, Any]:
        response = self._request(
            "POST",
            f"/api/v1/devices/{self.device_id}/recognition-events",
            payload=payload,
            honor_retry_after=True,
        )
        invalid_ack = ApiCallError(
            response.status_code, retryable=False, acknowledgement_uncertain=True
        )
        if response.status_code != 200:
            raise invalid_ack
        try:
            result = response.json()
            if not isinstance(result, dict):
                raise invalid_ack
            if UUID(str(result.get("event_id"))) != UUID(str(payload.get("event_id"))):
                raise invalid_ack
            UUID(str(result.get("recognition_event_id")))
            decision = result.get("decision")
            attendance = result["attendance"]
            if decision == "attendance_recorded":
                if not isinstance(attendance, dict):
                    raise invalid_ack
                status = attendance.get("status")
                if (
                    not isinstance(status, str)
                    or status not in {"present", "late", "absent", "excused"}
                    or UUID(str(attendance.get("student_id")))
                    != UUID(str(payload.get("student_id")))
                    or UUID(str(attendance.get("session_id")))
                    != UUID(str(payload.get("session_id")))
                ):
                    raise invalid_ack
            elif decision != "no_attendance" or attendance is not None:
                raise invalid_ack
        except (KeyError, ValueError) as exc:
            raise invalid_ack from exc

        # Accept the Core decision for this event, not merely any JSON object
        # with HTTP 200. A false acknowledgement deletes the only queued copy.
        if result.get("outcome") != payload.get("outcome") or not isinstance(
            result.get("replayed"), bool
        ):
            raise invalid_ack
        return cast(dict[str, Any], result)

    def fetch_runtime_configuration(self) -> dict[str, object]:
        response = self._request(
            "GET", f"/api/v1/devices/{self.device_id}/runtime-configuration"
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiCallError(response.status_code, retryable=False) from exc
        if not isinstance(payload, dict):
            raise ApiCallError(response.status_code, retryable=False)
        return cast(dict[str, object], payload)

    def report_runtime_configuration(
        self, *, revision: int, status: str, error_code: str | None = None
    ) -> None:
        payload: dict[str, object] = {"revision": revision, "status": status}
        if error_code is not None:
            payload["error_code"] = error_code
        self._request(
            "POST",
            f"/api/v1/devices/{self.device_id}/runtime-configuration/status",
            payload=payload,
        )

    def _persist_rotated_credential(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        token = payload.get("token")
        expires_at = payload.get("expires_at")
        if not isinstance(token, str) or not token or not isinstance(expires_at, str):
            return
        path = self.settings.token_file
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as output:
                output.write(token + "\n")
                output.flush()
                os.fsync(output.fileno())
                temporary_path = Path(output.name)
            if os.name != "nt":
                temporary_path.chmod(0o600)
            os.replace(temporary_path, path)
        except OSError:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
            raise ApiCallError(None, retryable=True)


def cache_provider_for(client: CoreApiClient) -> Callable[[], dict[str, Any]]:
    """Expose the edge cache endpoint as an injectable source for service tests."""
    return client.fetch_active_session_cache
