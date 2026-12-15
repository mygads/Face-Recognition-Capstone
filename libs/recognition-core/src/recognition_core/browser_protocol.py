"""Bounded binary framing for supervised browser capture. No image persistence."""

from __future__ import annotations

import json
import struct
from collections.abc import Sequence
from typing import Any

MAX_FRAMES = 5
MIN_FRAMES = 3
MAX_FRAME_BYTES = 512 * 1024
MAX_BURST_BYTES = 4 + MAX_FRAMES * (4 + MAX_FRAME_BYTES)
MAX_METADATA_BYTES = 12 * 1024 * 1024
MAX_INTERNAL_BYTES = 4 + MAX_METADATA_BYTES + MAX_BURST_BYTES


def pack_frames(frames: Sequence[bytes]) -> bytes:
    if not MIN_FRAMES <= len(frames) <= MAX_FRAMES:
        raise ValueError("Expected three to five frames.")
    if any(not frame or len(frame) > MAX_FRAME_BYTES for frame in frames):
        raise ValueError("Invalid frame size.")
    if len(set(frames)) != len(frames):
        raise ValueError("Repeated identical frames are not accepted.")
    return struct.pack(">I", len(frames)) + b"".join(
        struct.pack(">I", len(frame)) + frame for frame in frames
    )


def unpack_frames(body: bytes) -> tuple[bytes, ...]:
    if not 4 <= len(body) <= MAX_BURST_BYTES:
        raise ValueError("Invalid burst size.")
    count = struct.unpack_from(">I", body)[0]
    if not MIN_FRAMES <= count <= MAX_FRAMES:
        raise ValueError("Expected three to five frames.")
    offset = 4
    frames = []
    for _ in range(count):
        if offset + 4 > len(body):
            raise ValueError("Truncated burst.")
        size = struct.unpack_from(">I", body, offset)[0]
        offset += 4
        if not 1 <= size <= MAX_FRAME_BYTES or offset + size > len(body):
            raise ValueError("Invalid frame size.")
        frame = body[offset : offset + size]
        if not frame.startswith(b"\xff\xd8") or not frame.endswith(b"\xff\xd9"):
            raise ValueError("Only complete JPEG frames are accepted.")
        frames.append(frame)
        offset += size
    if offset != len(body) or len(set(frames)) != count:
        raise ValueError("Unexpected trailing data or identical frames.")
    return tuple(frames)


def pack_internal(metadata: dict[str, Any], frames: Sequence[bytes]) -> bytes:
    encoded = json.dumps(metadata, separators=(",", ":"), allow_nan=False).encode()
    if not 1 <= len(encoded) <= MAX_METADATA_BYTES:
        raise ValueError("Invalid internal metadata size.")
    return struct.pack(">I", len(encoded)) + encoded + pack_frames(frames)


def unpack_internal(body: bytes) -> tuple[dict[str, Any], tuple[bytes, ...]]:
    if not 8 <= len(body) <= MAX_INTERNAL_BYTES:
        raise ValueError("Invalid internal request size.")
    length = struct.unpack_from(">I", body)[0]
    if not 1 <= length <= MAX_METADATA_BYTES or 4 + length >= len(body):
        raise ValueError("Invalid internal metadata size.")
    metadata = json.loads(body[4 : 4 + length])
    if not isinstance(metadata, dict):
        raise ValueError("Invalid internal metadata.")
    return metadata, unpack_frames(body[4 + length :])


def burst_feedback(reasons: Sequence[str]) -> str:
    """A consistent non-match only describes this burst and the current roster."""
    if len(reasons) >= MIN_FRAMES and all(r == "top1_below_threshold" for r in reasons):
        return "no_roster_match"
    return capture_feedback(reasons[-1] if reasons else None)


def capture_feedback(reason: str | None) -> str:
    """Allow safe cues only. Do not disclose candidates, scores or PAD details."""
    if reason in (
        "no_roster_match",
        "no_face",
        "multiple_faces",
        "face_too_small",
        "frame_blurry",
        "lighting_out_of_range",
    ):
        return reason
    return "face_not_verified"
