"""Signed review receipts without a server-side queue of biometric material."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import time
from uuid import UUID, uuid4

from presensi_api.api.errors import ApiProblem
from presensi_api.api.security.config import AuthSettings

REVIEW_TTL_SECONDS = 10 * 60
MAX_REVIEW_TOKEN_LENGTH = 180
_TOKEN = re.compile(
    r"v1\.([0-9a-f]{32})\.([1-9][0-9]{0,10})\.([0-9a-f]{64})\.([0-9a-f]{64})"
)


def _current_second() -> int:
    return int(time())


def _key() -> bytes:
    root_key = AuthSettings.from_environment().signing_secret.encode("utf-8")
    # Purpose separation: enrollment receipts are not login tokens and never
    # use the same MAC key directly.
    return hmac.digest(root_key, b"presensi:enrollment-review:key:v1", "sha256")


def _frames_digest(frames: list[bytes]) -> bytes:
    digest = hashlib.sha256()
    for frame in frames:
        # Length framing binds ordering and boundaries, not only concatenation.
        digest.update(len(frame).to_bytes(4, "big"))
        digest.update(frame)
    return digest.digest()


@dataclass(frozen=True)
class ReviewFacts:
    model_name: str
    model_version: str
    accepted_frames: int
    rejected_frames: int
    template_count: int
    has_duplicate_warning: bool
    existing_batch: str = ""
    selected_photos: tuple[int, ...] = ()

    def proof(self, key: bytes, batch_id: UUID) -> bytes:
        payload = json.dumps(
            (
                self.model_name,
                self.model_version,
                self.accepted_frames,
                self.rejected_frames,
                self.template_count,
                self.has_duplicate_warning,
                self.existing_batch,
                self.selected_photos,
            ),
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return hmac.digest(
            key, b"context:" + batch_id.bytes + payload.encode(), "sha256"
        )


@dataclass(frozen=True)
class ReviewReceipt:
    batch_id: UUID
    expires: int
    context_proof: bytes = field(repr=False)

    @property
    def expires_at(self) -> datetime:
        return datetime.fromtimestamp(self.expires, UTC)

    def assert_fresh(self) -> None:
        if _current_second() >= self.expires:
            raise ApiProblem(
                409,
                "enrollment_review_expired",
                "Waktu peninjauan habis. Tinjau ulang capture sebelum menyimpan.",
            )

    def assert_matches(self, facts: ReviewFacts) -> None:
        if not hmac.compare_digest(
            self.context_proof, facts.proof(_key(), self.batch_id)
        ):
            raise ApiProblem(
                409,
                "enrollment_review_changed",
                "Hasil pemeriksaan berubah. Tinjau ulang capture sebelum menyimpan.",
            )


def _input_proof(
    key: bytes,
    receipt: ReviewReceipt,
    actor_id: UUID,
    student_id: UUID,
    frames: list[bytes],
) -> bytes:
    return hmac.digest(
        key,
        b"input:"
        + receipt.batch_id.bytes
        + receipt.expires.to_bytes(8, "big")
        + receipt.context_proof
        + actor_id.bytes
        + student_id.bytes
        + _frames_digest(frames),
        "sha256",
    )


def issue_review_token(
    actor_id: UUID,
    student_id: UUID,
    frames: list[bytes],
    facts: ReviewFacts,
) -> tuple[str, datetime]:
    key = _key()
    batch_id = uuid4()
    receipt = ReviewReceipt(
        batch_id,
        _current_second() + REVIEW_TTL_SECONDS,
        facts.proof(key, batch_id),
    )
    signature = _input_proof(key, receipt, actor_id, student_id, frames)
    return (
        f"v1.{batch_id.hex}.{receipt.expires}."
        f"{receipt.context_proof.hex()}.{signature.hex()}",
        receipt.expires_at,
    )


def verify_review_token(
    token: str, actor_id: UUID, student_id: UUID, frames: list[bytes]
) -> ReviewReceipt:
    match = _TOKEN.fullmatch(token)
    if match is not None:
        batch, expires, context, signature = match.groups()
        receipt = ReviewReceipt(UUID(batch), int(expires), bytes.fromhex(context))
        if hmac.compare_digest(
            bytes.fromhex(signature),
            _input_proof(_key(), receipt, actor_id, student_id, frames),
        ):
            receipt.assert_fresh()
            return receipt
    raise ApiProblem(
        409,
        "enrollment_review_invalid",
        "Peninjauan ini tidak sesuai dengan capture atau pilihan siswa.",
    )
