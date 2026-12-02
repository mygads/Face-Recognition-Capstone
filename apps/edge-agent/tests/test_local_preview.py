from __future__ import annotations

import json
import socket
import sys
import time
import urllib.error
import urllib.request
from dataclasses import replace
from http.client import HTTPResponse
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import httpx
import pytest

from presensi_edge_agent.config import EdgeConfigError, load_config
from presensi_edge_agent.local_preview import LocalCameraPreview

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE_CONFIG = ROOT / "apps" / "edge-agent" / "config" / "edge-agent.example.yaml"
ORIGIN = "http://127.0.0.1:5173"


class FakeOperatorResponse:
    def __init__(self, roles: list[str] | None = None) -> None:
        self.is_success = roles is not None
        self._roles = roles or []

    def json(self) -> dict[str, object]:
        return {
            "roles": self._roles,
            "must_change_password": False,
        }


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _request(
    port: int,
    path: str,
    *,
    method: str = "GET",
    token: str | None = None,
    origin: str = ORIGIN,
    payload: dict[str, object] | None = None,
) -> HTTPResponse:
    headers = {"Origin": origin}
    if token is not None:
        headers["X-Presensi-Preview-Token"] = token
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers=headers,
        data=data,
        method=method,
    )
    return cast(HTTPResponse, urllib.request.urlopen(request, timeout=2))


def _start_preview(
    monkeypatch: pytest.MonkeyPatch,
    roles: list[str] | None = None,
    *,
    device_id: UUID | None = None,
) -> tuple[LocalCameraPreview, int, str]:
    config = load_config(EXAMPLE_CONFIG)
    config = replace(
        config,
        device_id=device_id if device_id is not None else config.device_id,
        preview=replace(config.preview, port=_free_port()),
    )
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *_args, **_kwargs: FakeOperatorResponse(roles),
    )
    preview = LocalCameraPreview(config)
    preview.start()
    request = urllib.request.Request(
        f"http://127.0.0.1:{config.preview.port}/v1/session",
        headers={"Origin": ORIGIN, "Authorization": "Bearer synthetic-operator-token"},
        method="POST",
    )
    response = urllib.request.urlopen(request, timeout=2)
    token = json.loads(response.read())["preview_token"]
    return preview, config.preview.port, token


def test_preview_requires_operator_session_and_serves_no_store_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, token = _start_preview(monkeypatch, ["ADMIN"])
    try:
        assert preview.has_active_viewer() is True
        preview.update_status(
            camera_open=True,
            session_active=True,
            recognition_state="waiting_for_calibration",
            display_name=None,
        )
        preview.update_camera_observation(
            {
                "state": "ready",
                "message": "Frame siap diperiksa.",
                "frame_width": 1280,
                "frame_height": 720,
                "face_count": 1,
                "faces": [
                    {
                        "x": 0.5,
                        "y": 0.25,
                        "width": 0.15,
                        "height": 0.3,
                        "landmarks": [
                            [0.43, 0.38],
                            [0.58, 0.38],
                            [0.505, 0.52],
                            [0.45, 0.64],
                            [0.56, 0.64],
                        ],
                        "acceptable": True,
                        "role": "primary",
                        "is_primary": True,
                        "quality_score": 0.9,
                        "embedding": [1.0, 2.0],
                        "student_name": "Should not be exposed",
                    }
                ],
            }
        )
        preview.update_diagnostic_candidate(" Candidate Adult\n", 0.902)
        with pytest.raises(urllib.error.HTTPError) as unauthorized:
            _request(port, "/v1/status")
        assert unauthorized.value.code == 401

        response = _request(port, "/v1/status", token=token)
        status = json.loads(response.read())
        assert status["camera_open"] is True
        assert status["recognition_state"] == "waiting_for_calibration"
        assert status["display_name"] is None
        assert status["camera_observation"]["state"] == "ready"
        assert status["camera_observation"]["faces"][0]["landmarks"] == [
            [0.43, 0.38],
            [0.58, 0.38],
            [0.505, 0.52],
            [0.45, 0.64],
            [0.56, 0.64],
        ]
        assert status["camera_observation"]["faces"][0]["role"] == "primary"
        assert status["camera_observation"]["faces"][0]["is_primary"] is True
        candidate = status["diagnostic_candidate"]
        assert isinstance(candidate, dict)
        assert candidate["display_name"] == "Candidate Adult"
        assert candidate["similarity"] == pytest.approx(0.902)
        serialized_status = json.dumps(status)
        assert "embedding" not in serialized_status.lower()
        assert "student_id" not in candidate
        assert "should not be exposed" not in serialized_status.lower()
        _request(port, "/v1/session", method="DELETE", token=token)
        assert preview.has_active_viewer() is False
        assert response.headers["Cache-Control"].startswith("no-store")
        assert response.headers["Access-Control-Allow-Origin"] == ORIGIN
    finally:
        preview.stop()


def test_preview_exposes_name_only_for_confirmed_attendance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, token = _start_preview(monkeypatch, ["ADMIN"])
    try:
        preview.update_attendance_result(
            "pending", attendance_status=None, display_name="Must stay hidden"
        )
        pending = json.loads(_request(port, "/v1/status", token=token).read())
        assert "display_name" not in pending["attendance_result"]

        preview.update_attendance_result(
            "recorded",
            attendance_status="present",
            display_name=" Synthetic Adult Volunteer\n",
            class_name=" Synthetic Biology Class\n",
        )
        recorded = json.loads(_request(port, "/v1/status", token=token).read())
        assert (
            recorded["attendance_result"]["display_name"] == "Synthetic Adult Volunteer"
        )
        assert recorded["attendance_result"]["class_name"] == "Synthetic Biology Class"

        preview.update_attendance_result(
            "recorded", attendance_status="present", display_name="X" * 150
        )
        bounded = json.loads(_request(port, "/v1/status", token=token).read())
        assert len(bounded["attendance_result"]["display_name"]) == 120
    finally:
        preview.stop()


def test_preview_rejects_non_local_origins_and_unauthorized_roles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_config(EXAMPLE_CONFIG)
    config = replace(config, preview=replace(config.preview, port=_free_port()))
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *_args, **_kwargs: FakeOperatorResponse(["TEACHER"]),
    )
    preview = LocalCameraPreview(config)
    preview.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as bad_origin:
            _request(config.preview.port, "/v1/status", origin="https://attacker.test")
        assert bad_origin.value.code == 403

        request = urllib.request.Request(
            f"http://127.0.0.1:{config.preview.port}/v1/session",
            headers={"Origin": ORIGIN, "Authorization": "Bearer synthetic-token"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as forbidden_role:
            urllib.request.urlopen(request, timeout=2)
        assert forbidden_role.value.code == 403
    finally:
        preview.stop()


def test_preview_encodes_only_an_in_memory_downscaled_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Frame:
        shape = (360, 800, 3)

        def copy(self) -> Frame:
            return self

    class Encoded:
        def tobytes(self) -> bytes:
            return b"\xff\xd8synthetic-jpeg\xff\xd9"

    resized: list[tuple[int, int]] = []

    def resize(_frame: object, size: tuple[int, int], **_kwargs: object) -> Frame:
        resized.append(size)
        return Frame()

    fake_cv2: Any = SimpleNamespace(
        INTER_AREA=1,
        IMWRITE_JPEG_QUALITY=2,
        resize=resize,
        imencode=lambda *_args, **_kwargs: (True, Encoded()),
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    preview, port, token = _start_preview(monkeypatch, ["LABORANT"])
    try:
        preview.update_frame(Frame())
        response = _request(port, "/v1/frame.jpg", token=token)
        assert response.headers["Content-Type"] == "image/jpeg"
        assert response.read().startswith(b"\xff\xd8")
        assert resized == [(640, 288)]

        preview.clear_frame()
        with pytest.raises(urllib.error.HTTPError) as unavailable:
            _request(port, "/v1/frame.jpg", token=token)
        assert unavailable.value.code == 503
    finally:
        preview.stop()


def test_preview_keeps_each_camera_frame_without_a_second_fps_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Frame:
        shape = (240, 320, 3)

    encoded_frames: list[bytes] = []

    class Encoded:
        def __init__(self, value: bytes) -> None:
            self.value = value

        def tobytes(self) -> bytes:
            return self.value

    def encode(*_args: object, **_kwargs: object) -> tuple[bool, Encoded]:
        value = f"frame-{len(encoded_frames) + 1}".encode()
        encoded_frames.append(value)
        return True, Encoded(value)

    fake_cv2: Any = SimpleNamespace(
        IMWRITE_JPEG_QUALITY=2,
        imencode=encode,
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    preview, _port, _token = _start_preview(monkeypatch, ["LABORANT"])
    # Reproduces a low FPS driver configuration: the browser preview should
    # still publish every capture-loop frame that arrives sooner than this.
    preview.config = replace(
        preview.config,
        camera=replace(preview.config.camera, fps=1),
    )
    try:
        assert preview.update_frame(Frame()) is True
        assert preview.update_frame(Frame()) is True
        assert encoded_frames == [b"frame-1", b"frame-2"]
        with preview._lock:
            assert preview._jpeg_frame == b"frame-2"
    finally:
        preview.stop()


def _nth_marker_end(buf: bytes, marker: bytes, count: int) -> int | None:
    """Offset tepat setelah kemunculan marker ke-count (None bila belum ada)."""
    if count < 1:
        raise ValueError("count must be positive.")
    start = 0
    for _ in range(count):
        found = buf.find(marker, start)
        if found < 0:
            return None
        start = found + len(marker)
    return start


def _read_stream_until(
    sock: socket.socket,
    marker: bytes,
    count: int,
    buf: bytearray,
    deadline_s: float = 10.0,
) -> bytes:
    # Stream MJPEG tak-berujung: kumpulkan sampai marker terlihat beberapa
    # kali. http.client tak cocok di sini (read(n) pada body tanpa
    # Content-Length menunggu EOF, bukan n byte). Hanya byte sampai akhir
    # marker ke-count yang dikembalikan; sisanya dipertahankan di buf untuk
    # pembacaan berikutnya. Tanpa ini, header HTTP dan frame multipart
    # pertama yang tiba dalam satu segmen TCP akan saling menelan.
    import time as _time

    sock.settimeout(deadline_s)
    deadline = _time.monotonic() + deadline_s
    while True:
        end = _nth_marker_end(bytes(buf), marker, count)
        if end is not None:
            out = bytes(buf[:end])
            del buf[:end]
            return out
        if _time.monotonic() > deadline:
            break
        try:
            piece = sock.recv(4096)
        except TimeoutError:
            break
        if not piece:
            break
        buf += piece
    out = bytes(buf)
    del buf[:]
    return out


def _open_stream(
    port: int, path: str, headers: dict[str, str] | None = None
) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    extra_headers = "".join(
        f"{name}: {value}\r\n" for name, value in (headers or {}).items()
    )
    sock.sendall(
        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"{extra_headers}Connection: close\r\n\r\n".encode()
    )
    return sock


def test_jpeg_rejects_stale_cache_and_exposes_stable_sequence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = SimpleNamespace(shape=(240, 320, 3))
    encoded = SimpleNamespace(tobytes=lambda: b"\xff\xd8synthetic-jpeg\xff\xd9")
    fake_cv2 = SimpleNamespace(
        IMWRITE_JPEG_QUALITY=2,
        imencode=lambda *_args, **_kwargs: (True, encoded),
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    preview, port, token = _start_preview(monkeypatch, ["LABORANT"])
    sequence_header = "X-Presensi-Frame-Sequence"
    try:
        with _request(port, "/v1/status", token=token) as response:
            status = json.loads(response.read())
            assert status["frame_fresh"] is False
            assert status["frame_age_ms"] is None
        with _request(port, "/v1/kiosk-hint") as response:
            assert json.loads(response.read())["frame_fresh"] is False

        assert preview.update_frame(frame)
        with _request(port, "/v1/status", token=token) as response:
            status = json.loads(response.read())
            assert status["frame_fresh"] is True
            assert 0 <= status["frame_age_ms"] < 3000
        with _request(port, "/v1/kiosk-hint") as response:
            assert json.loads(response.read())["frame_fresh"] is True
        sequences = []
        for _ in range(2):
            with _request(port, "/v1/frame.jpg", token=token) as response:
                assert response.read() == encoded.tobytes()
                assert response.headers["Cache-Control"] == "no-store, max-age=0"
                assert (
                    response.headers["Access-Control-Expose-Headers"] == sequence_header
                )
                sequences.append(response.headers[sequence_header])
        assert sequences == ["1", "1"]

        with preview._lock:
            preview._last_frame_at = time.monotonic() - 10
        fake_cv2.imencode = lambda *_args, **_kwargs: (False, None)
        assert not preview.update_frame(frame)
        with _request(port, "/v1/status", token=token) as response:
            status = json.loads(response.read())
            assert status["frame_fresh"] is False
            assert status["frame_age_ms"] >= 10000
        with _request(port, "/v1/kiosk-hint") as response:
            assert json.loads(response.read())["frame_fresh"] is False
        with pytest.raises(urllib.error.HTTPError) as stale:
            _request(port, "/v1/frame.jpg", token=token)
        assert stale.value.code == 503
        assert stale.value.headers[sequence_header] is None
        assert json.loads(stale.value.read()) == {"error": "camera_frame_unavailable"}

        fake_cv2.imencode = lambda *_args, **_kwargs: (True, encoded)
        assert not preview.update_frame(frame, captured_at=time.monotonic() - 10)
        assert preview.update_frame(frame)
        with _request(port, "/v1/frame.jpg", token=token) as response:
            assert response.headers[sequence_header] == "2"
    finally:
        preview.stop()


def test_preview_drops_expired_and_invalidated_frames_before_jpeg_encode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = SimpleNamespace(shape=(240, 320, 3))
    encoded = SimpleNamespace(tobytes=lambda: b"synthetic-jpeg")
    calls: list[object] = []

    def encode(*_args: object, **_kwargs: object) -> tuple[bool, object]:
        calls.append(frame)
        return True, encoded

    monkeypatch.setitem(
        sys.modules,
        "cv2",
        SimpleNamespace(IMWRITE_JPEG_QUALITY=2, imencode=encode),
    )
    preview = LocalCameraPreview(load_config(EXAMPLE_CONFIG))
    assert not preview.update_frame(frame, captured_at=time.monotonic() - 4)
    captured_at_before_clear = time.monotonic()
    preview.clear_frame()
    assert not preview.update_frame(frame, captured_at=captured_at_before_clear)
    assert calls == []
    assert preview._jpeg_sequence == 0

    assert preview.update_frame(frame)
    assert len(calls) == 1
    assert preview._jpeg_sequence == 1


def test_camera_clear_cannot_be_undone_by_in_flight_encode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = SimpleNamespace(shape=(240, 320, 3))
    encoded = SimpleNamespace(tobytes=lambda: b"\xff\xd8synthetic-jpeg\xff\xd9")
    preview = LocalCameraPreview(load_config(EXAMPLE_CONFIG))

    def encode_and_clear(*_args: object, **_kwargs: object) -> tuple[bool, object]:
        preview.clear_frame()
        return True, encoded

    fake_cv2 = SimpleNamespace(IMWRITE_JPEG_QUALITY=2, imencode=encode_and_clear)
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    assert not preview.update_frame(frame)
    assert preview._jpeg_frame is None
    assert preview._jpeg_sequence == 0


@pytest.mark.parametrize("stream_path", ["/v1/stream", "/v1/kiosk-stream"])
def test_mjpeg_waits_for_new_frame_instead_of_sending_stale_cache(
    monkeypatch: pytest.MonkeyPatch, stream_path: str
) -> None:
    import time

    frame = SimpleNamespace(shape=(240, 320, 3))
    content = b"\xff\xd8synthetic-jpeg\xff\xd9"
    fake_cv2 = SimpleNamespace(
        IMWRITE_JPEG_QUALITY=2,
        imencode=lambda *_args, **_kwargs: (
            True,
            SimpleNamespace(tobytes=lambda: content),
        ),
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    preview, port, token = _start_preview(monkeypatch, ["LABORANT"])
    try:
        assert preview.update_frame(frame)
        with preview._lock:
            preview._last_frame_at = time.monotonic() - 10
        path = (
            f"{stream_path}?token={token}"
            if stream_path == "/v1/stream"
            else stream_path
        )
        with _open_stream(port, path, headers={"Origin": ORIGIN}) as sock:
            buf = bytearray()
            head = _read_stream_until(sock, b"\r\n\r\n", 1, buf)
            assert b"200 OK" in head
            assert not _read_stream_until(
                sock, b"--presensi-frame", 1, buf, deadline_s=0.1
            )
            assert preview.update_frame(frame)
            first_part = _read_stream_until(sock, content, 1, buf, deadline_s=2)
            assert first_part.startswith(b"--presensi-frame\r\n")
            assert first_part.endswith(content)
            if stream_path == "/v1/stream":
                with _request(port, "/v1/session", method="DELETE", token=token):
                    pass
    finally:
        preview.stop()


def test_preview_stream_waits_for_first_frame_and_allows_web_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Frame:
        shape = (240, 320, 3)

        def copy(self) -> "Frame":
            return self

    class Encoded:
        def tobytes(self) -> bytes:
            return b"\xff\xd8synthetic-jpeg\xff\xd9"

    fake_cv2: Any = SimpleNamespace(
        INTER_AREA=1,
        IMWRITE_JPEG_QUALITY=2,
        resize=lambda _frame, _size, **_kwargs: Frame(),
        imencode=lambda *_args, **_kwargs: (True, Encoded()),
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    preview, port, token = _start_preview(monkeypatch, ["LABORANT"])
    try:
        sock = _open_stream(
            port,
            f"/v1/stream?token={token}",
            headers={"Origin": ORIGIN},
        )
        try:
            buf = bytearray()
            headers = _read_stream_until(sock, b"\r\n\r\n", 1, buf)
            assert b"200 OK" in headers
            assert b"Access-Control-Allow-Origin: " + ORIGIN.encode() in headers
            assert b"--presensi-frame" not in headers

            assert preview.update_frame(Frame()) is True
            first_boundary = _read_stream_until(
                sock, b"--presensi-frame", 1, buf, deadline_s=2
            )
            assert first_boundary.endswith(b"--presensi-frame")
        finally:
            sock.close()
    finally:
        preview.stop()


def test_preview_stream_serves_multipart_frames_with_query_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Frame:
        shape = (360, 800, 3)

        def copy(self) -> "Frame":
            return self

    class Encoded:
        def tobytes(self) -> bytes:
            return b"\xff\xd8synthetic-jpeg\xff\xd9"

    fake_cv2: Any = SimpleNamespace(
        INTER_AREA=1,
        IMWRITE_JPEG_QUALITY=2,
        resize=lambda _frame, _size, **_kwargs: Frame(),
        imencode=lambda *_args, **_kwargs: (True, Encoded()),
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    preview, port, token = _start_preview(monkeypatch, ["LABORANT"])
    try:
        preview.update_frame(Frame())

        sock = _open_stream(port, f"/v1/stream?token={token}")
        try:
            buf = bytearray()
            head = _read_stream_until(sock, b"\r\n\r\n", 1, buf)
            assert b"200 OK" in head
            assert b"multipart/x-mixed-replace; boundary=presensi-frame" in head
            # Batas baca tepat di akhir marker: payload frame pertama
            # (header part + JPEG) terbaca pada segmen berikutnya, utuh
            # walau tiba bergabung dengan header HTTP atau boundary kedua.
            first_boundary = _read_stream_until(sock, b"--presensi-frame", 1, buf)
            assert first_boundary.endswith(b"--presensi-frame")
            # Frame kedua hanya dikirim setelah ada frame baru (tanpa
            # handshake ulang): simulasikan frame berikutnya dari kamera.
            import time as _time2

            _time2.sleep(0.2)
            assert preview.update_frame(Frame()) is True
            first_frame = _read_stream_until(sock, b"--presensi-frame", 1, buf)
            assert b"\xff\xd8synthetic-jpeg\xff\xd9" in first_frame
            _time2.sleep(0.2)
            assert preview.update_frame(Frame()) is True
            second_frame = _read_stream_until(sock, b"--presensi-frame", 1, buf)
            assert b"\xff\xd8synthetic-jpeg\xff\xd9" in second_frame
        finally:
            sock.close()

        # Token query wajib: tanpa token atau token salah ditolak.
        for bad_path in ("/v1/stream", "/v1/stream?token=salah"):
            bad = _open_stream(port, bad_path)
            try:
                head = _read_stream_until(bad, b"\r\n\r\n", 1, bytearray())
                assert b"401" in head.split(b"\r\n")[0]
            finally:
                bad.close()

        # Stream berhenti setelah sesi dicabut (tidak menggantung thread).
        sock = _open_stream(port, f"/v1/stream?token={token}")
        try:
            buf2 = bytearray()
            assert _read_stream_until(sock, b"--presensi-frame", 1, buf2)
            _request(port, "/v1/session", method="DELETE", token=token)
            rest = _read_stream_until(sock, b"__never__", 1, buf2, deadline_s=10.0)
            assert b"--presensi-frame" not in rest
        finally:
            sock.close()
    finally:
        preview.stop()


def test_local_diagnostics_keep_only_aggregate_scores_and_hide_unusable_margin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, token = _start_preview(monkeypatch, ["ADMIN"])
    student_id = UUID("33000000-0000-4000-8000-000000000003")
    try:
        preview.update_status(camera_open=True, session_active=True)
        preview.update_calibration_students(
            ((student_id, "Synthetic Adult Volunteer"),),
            gallery_identity_count=1,
        )
        response = _request(
            port,
            "/v1/calibration-sample",
            method="POST",
            token=token,
            payload={"phase": "genuine", "student_id": str(student_id)},
        )
        assert response.status == 202
        preview.complete_calibration_sample(
            top1_similarity=0.81,
            top1_top2_margin=1.81,
            expected_identity_match=True,
        )

        response = _request(port, "/v1/status", token=token)
        status = json.loads(response.read())
        calibration = status["calibration"]
        assert calibration["gallery_identity_count"] == 1
        assert calibration["margin_interpretable"] is False
        assert calibration["genuine"] == {
            "sample_count": 1,
            "top1_min": 0.81,
            "top1_mean": 0.81,
            "top1_max": 0.81,
            "identity_match_count": 1,
        }
        serialized = json.dumps(calibration)
        assert "embedding" not in serialized.lower()
        assert "values" not in calibration["genuine"]
        assert "photo" not in serialized.lower()
    finally:
        preview.stop()


def test_local_diagnostic_sample_requires_active_session_and_operator_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, token = _start_preview(monkeypatch, ["LABORANT"])
    student_id = UUID("33000000-0000-4000-8000-000000000003")
    try:
        with pytest.raises(urllib.error.HTTPError) as unauthorized:
            _request(
                port,
                "/v1/calibration-sample",
                method="POST",
                payload={"phase": "impostor"},
            )
        assert unauthorized.value.code == 401

        preview.update_calibration_students(
            ((student_id, "Synthetic Adult Volunteer"),),
            gallery_identity_count=1,
        )
        with pytest.raises(urllib.error.HTTPError) as inactive:
            _request(
                port,
                "/v1/calibration-sample",
                method="POST",
                token=token,
                payload={"phase": "impostor"},
            )
        assert inactive.value.code == 400
        assert json.loads(inactive.value.read()) == {"error": "session_unavailable"}
    finally:
        preview.stop()


def test_local_diagnostics_show_margin_only_for_multiple_template_identities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, token = _start_preview(monkeypatch, ["ADMIN"])
    first_student = UUID("33000000-0000-4000-8000-000000000003")
    second_student = UUID("33000000-0000-4000-8000-000000000004")
    try:
        preview.update_status(camera_open=True, session_active=True)
        preview.update_calibration_students(
            ((first_student, "Synthetic Adult Volunteer"),),
            gallery_identity_count=1,
        )
        assert preview.request_calibration_sample("genuine", str(first_student)) is None
        preview.complete_calibration_sample(
            top1_similarity=0.81,
            top1_top2_margin=1.81,
            expected_identity_match=True,
        )

        preview.update_calibration_students(
            (
                (first_student, "Synthetic Adult Volunteer"),
                (second_student, "Another Synthetic Adult Volunteer"),
            ),
            gallery_identity_count=2,
        )
        assert preview.request_calibration_sample("impostor", None) is None
        preview.complete_calibration_sample(
            top1_similarity=0.54,
            top1_top2_margin=0.08,
            expected_identity_match=None,
        )

        status = json.loads(_request(port, "/v1/status", token=token).read())
        calibration = status["calibration"]
        assert calibration["margin_interpretable"] is True
        assert calibration["genuine"]["sample_count"] == 0
        assert calibration["impostor"] == {
            "sample_count": 1,
            "top1_min": 0.54,
            "top1_mean": 0.54,
            "top1_max": 0.54,
            "margin_min": 0.08,
            "margin_mean": 0.08,
            "margin_max": 0.08,
        }
    finally:
        preview.stop()


def test_preview_config_rejects_non_loopback_bind_host(tmp_path: Path) -> None:
    config_text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    config_text = config_text.replace("bind_host: 127.0.0.1", "bind_host: 0.0.0.0", 1)
    config_path = tmp_path / "edge-agent.yaml"
    config_path.write_text(config_text, encoding="utf-8")

    with pytest.raises(EdgeConfigError, match="loopback"):
        load_config(config_path)


def test_preview_session_slides_expiry_while_watched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, token = _start_preview(monkeypatch, ["ADMIN"])
    try:
        first_expiry = preview._sessions[token]
        _request(port, "/v1/status", token=token).read()
        second_expiry = preview._sessions[token]
        # Activity extends the session instead of forcing a re-authenticate
        # round-trip in the middle of an operator watch.
        assert second_expiry > first_expiry
        assert preview.has_active_viewer() is True
    finally:
        preview.stop()


def test_kiosk_hint_serves_generic_state_without_token_or_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, token = _start_preview(monkeypatch, ["ADMIN"])
    try:
        preview.update_status(
            camera_open=True,
            session_active=True,
            recognition_state="retry_frontal",
            recognition_reason_code="single_identity_gallery",
            display_name="Siswa Rahasia",
        )
        preview.update_diagnostic_candidate("Siswa Rahasia", 0.95)
        preview.update_camera_observation(
            {
                "state": "ready",
                "message": "Frame siap diperiksa.",
                "frame_width": 640,
                "frame_height": 480,
                "face_count": 1,
                "faces": [
                    {
                        "x": 0.5,
                        "y": 0.25,
                        "width": 0.15,
                        "height": 0.3,
                        "landmarks": [
                            [0.43, 0.38],
                            [0.58, 0.38],
                            [0.505, 0.52],
                            [0.45, 0.64],
                            [0.56, 0.64],
                        ],
                        "acceptable": True,
                        "quality_score": 0.9,
                        "embedding": [9.0, 9.0],
                        "student_name": "Siswa Rahasia",
                    }
                ],
            }
        )
        preview.update_attendance_result("pending")
        # Tanpa token dan tanpa Origin allowlist: tetap 200 via loopback.
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/kiosk-hint", method="GET"
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            assert response.status == 200
            assert response.headers.get("Access-Control-Allow-Private-Network") == (
                "true"
            )
            hint = json.loads(response.read())
        assert hint["session_active"] is True
        assert hint["camera_open"] is True
        assert hint["recognition_state"] == "retry_frontal"
        assert hint["recognition_reason_code"] == "single_identity_gallery"
        assert hint["face_present"] is True
        assert hint["face_count"] == 1
        assert hint["attendance_result"] == "pending"
        serialized = json.dumps(hint)
        assert "Siswa Rahasia" not in serialized
        assert "display_name" not in hint
        # Public kiosk only needs coarse geometry and role/quality booleans.
        assert isinstance(hint.get("faces"), list) and len(hint["faces"]) == 1
        face = hint["faces"][0]
        assert face["acceptable"] is True
        assert "landmarks" not in face
        assert "quality_score" not in face
        assert "reason_codes" not in face
        preview.update_attendance_result(
            "recorded", "present", "Siswa Rahasia", "Kelas Rahasia"
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            recorded_hint = json.loads(response.read())
        assert recorded_hint["attendance_result"] is None
        assert "Rahasia" not in json.dumps(recorded_hint)
        assert "embedding" not in serialized.lower()
        assert "student_name" not in serialized
        assert "diagnostic_candidate" not in hint
        # Poll kiosk-hint menandai konsumen agar diagnostik wajah tetap jalan.
        assert preview.has_kiosk_hint_consumer() is True
    finally:
        preview.stop()


def test_kiosk_hint_reports_local_device_id_for_pairing_check() -> None:
    """Hint memuat device_id agent lokal (None bila belum diprovision)."""
    config = load_config(EXAMPLE_CONFIG)
    preview = LocalCameraPreview(config)
    try:
        assert preview.kiosk_hint()["device_id"] is None
        provisioned = replace(config, device_id=UUID(int=4242))
        preview_provisioned = LocalCameraPreview(provisioned)
        try:
            assert preview_provisioned.kiosk_hint()["device_id"] == str(UUID(int=4242))
        finally:
            preview_provisioned.stop()
    finally:
        preview.stop()


def test_operator_status_reports_local_device_id_for_preview_pairing() -> None:
    config = load_config(EXAMPLE_CONFIG)
    preview = LocalCameraPreview(config)
    try:
        assert preview.status()["device_id"] is None
        provisioned = replace(config, device_id=UUID(int=4242))
        preview_provisioned = LocalCameraPreview(provisioned)
        try:
            assert preview_provisioned.status()["device_id"] == str(UUID(int=4242))
        finally:
            preview_provisioned.stop()
    finally:
        preview.stop()


def test_kiosk_hint_hides_stale_face_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, _token = _start_preview(monkeypatch, ["ADMIN"])
    try:
        import time as _time

        start = _time.monotonic()
        clock = start
        monkeypatch.setattr(_time, "monotonic", lambda: clock)
        preview.update_status(camera_open=True, session_active=True)
        preview.update_camera_observation(
            {
                "state": "ready",
                "message": "Frame siap diperiksa.",
                "frame_width": 640,
                "frame_height": 480,
                "face_count": 2,
                "faces": [],
            }
        )
        assert preview.kiosk_hint()["face_present"] is True
        clock = start + 5.0
        preview.update_status(recognition_state="collecting")
        assert preview.kiosk_hint()["face_present"] is False
        assert preview.kiosk_hint()["face_count"] == 0
        assert preview.kiosk_hint()["observation_fresh"] is False
        assert preview.kiosk_hint()["faces"] == []
    finally:
        preview.stop()


def test_kiosk_stream_require_token_rejects_anonymous_loopback() -> None:
    """Deployment sekolah: tanpa token terkonfigurasi + require_token=True,
    hint dan stream kios menolak akses anonim meski dari loopback."""
    config = load_config(EXAMPLE_CONFIG)
    config = replace(
        config,
        preview=replace(
            config.preview, port=_free_port(), kiosk_stream_require_token=True
        ),
    )
    preview = LocalCameraPreview(config)
    preview.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as hint_denied:
            urllib.request.urlopen(
                f"http://127.0.0.1:{config.preview.port}/v1/kiosk-hint", timeout=2
            )
        assert hint_denied.value.code == 401
        # Param cache-buster retry=N milik FE diabaikan server (bukan token).
        with pytest.raises(urllib.error.HTTPError) as stream_denied:
            urllib.request.urlopen(
                f"http://127.0.0.1:{config.preview.port}/v1/kiosk-stream?retry=1",
                timeout=2,
            )
        assert stream_denied.value.code == 401
    finally:
        preview.stop()


def test_kiosk_hint_rejects_non_loopback_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, _token = _start_preview(monkeypatch, ["ADMIN"])
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/kiosk-hint",
            headers={"Host": "kiosk.sekolah.example"},
            method="GET",
        )
        with pytest.raises(urllib.error.HTTPError) as forbidden:
            urllib.request.urlopen(request, timeout=2)
        assert forbidden.value.code == 403

        preflight = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/kiosk-hint",
            headers={
                "Host": "kiosk.sekolah.example",
                "Origin": "http://127.0.0.1:5173",
            },
            method="OPTIONS",
        )
        with pytest.raises(urllib.error.HTTPError) as preflight_forbidden:
            urllib.request.urlopen(preflight, timeout=2)
        assert preflight_forbidden.value.code == 403
    finally:
        preview.stop()


def test_kiosk_hint_preflight_allows_private_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview, port, _token = _start_preview(monkeypatch, ["ADMIN"])
    try:
        preflight = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/kiosk-hint",
            headers={"Origin": ORIGIN},
            method="OPTIONS",
        )
        with urllib.request.urlopen(preflight, timeout=2) as response:
            assert response.status == 204
            assert response.headers.get("Access-Control-Allow-Private-Network") == (
                "true"
            )
            assert response.headers.get("Access-Control-Allow-Origin") == ORIGIN
    finally:
        preview.stop()


class _ScriptedSocket:
    """Socket palsu yang memuntahkan potongan byte sesuai skenario."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    def settimeout(self, _timeout: float) -> None:
        return None

    def recv(self, _size: int) -> bytes:
        if not self._chunks:
            return b""
        return self._chunks.pop(0)


def _drain(sock: _ScriptedSocket, marker: bytes, count: int, buf: bytearray) -> bytes:
    return _read_stream_until(sock, marker, count, buf)  # type: ignore[arg-type]


def test_stream_reader_keeps_unconsumed_bytes_after_marker() -> None:
    header = b"HTTP/1.1 200 OK\r\nContent-Type: x\r\n\r\n"
    frame = b"--presensi-frame\r\nContent-Type: image/jpeg\r\n\r\nJPEG1\r\n"
    # Header + frame pertama tiba dalam SATU segmen TCP: pembacaan header
    # tidak boleh menelan frame.
    buf = bytearray()
    head = _drain(_ScriptedSocket([header + frame]), b"\r\n\r\n", 1, buf)
    assert head == header
    first = _drain(_ScriptedSocket([]), b"--presensi-frame", 1, buf)
    assert first == b"--presensi-frame"
    rest = _drain(_ScriptedSocket([]), b"\r\n", 1, bytearray())
    assert rest == b""
    assert bytes(buf).startswith(b"\r\nContent-Type")


def test_stream_reader_survives_header_fragmentation() -> None:
    header = b"HTTP/1.1 200 OK\r\nContent-Type: x\r\n\r\n"
    pieces = [header[:10], header[10:20], header[20:], b"--presensi-frame\r\nX"]
    sock = _ScriptedSocket(pieces)
    buf = bytearray()
    head = _drain(sock, b"\r\n\r\n", 1, buf)
    assert head == header
    # Reader berhenti tepat saat marker terpenuhi: tidak prefetch.
    assert bytes(buf) == b""
    boundary = _drain(sock, b"--presensi-frame", 1, buf)
    assert boundary == b"--presensi-frame"
    assert bytes(buf) == b"\r\nX"


def test_stream_reader_counts_repeated_markers_across_chunks() -> None:
    buf = bytearray()
    sock = _ScriptedSocket([b"--a--", b"b----", b"a--"])
    out = _drain(sock, b"--", 3, buf)
    assert out == b"--a--b--"
    # Loop berhenti tepat saat hitungan terpenuhi (chunk ketiga tak tersentuh).
    assert bytes(buf) == b"--"


def test_stream_reader_returns_partial_on_deadline_without_data() -> None:
    buf = bytearray(b"incomplete")
    out = _drain(_ScriptedSocket([]), b"--presensi-frame", 1, buf)
    assert out == b"incomplete"
    assert bytes(buf) == b""


def test_face_payload_includes_normalized_landmarks() -> None:
    from presensi_edge_agent.camera_diagnostics import CameraFrameInspector
    from recognition_core.domain import BoundingBox, FaceDetection, FaceQuality

    inspector = CameraFrameInspector(
        detector=type(
            "StubDetector",
            (),
            {
                "detect": lambda self, frame: (
                    FaceDetection(
                        box=BoundingBox(100.0, 50.0, 200.0, 200.0),
                        confidence=0.9,
                        landmarks=(
                            (150.0, 120.0),
                            (250.0, 120.0),
                            (200.0, 180.0),
                            (160.0, 240.0),
                            (240.0, 240.0),
                        ),
                    ),
                )
            },
        )(),
        quality_assessor=type(
            "StubQuality",
            (),
            {
                "assess": lambda self, frame, detection: FaceQuality(
                    score=0.8,
                    acceptable=True,
                    signals=(("sharpness", 10.0),),
                    reason_codes=(),
                ),
                "min_face_pixels": 80,
                "min_laplacian_variance": 5.0,
                "min_brightness": 40.0,
                "max_brightness": 220.0,
            },
        )(),
    )
    import numpy as np

    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    diagnostics = inspector.inspect(frame)
    assert diagnostics.face_count == 1
    face = diagnostics.faces[0]
    assert len(face["landmarks"]) == 5
    for lx, ly in face["landmarks"]:
        assert 0.0 <= lx <= 1.0 and 0.0 <= ly <= 1.0


def test_kiosk_stream_serves_mjpeg_without_token_loopback_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import numpy as np

    preview, port, _token = _start_preview(monkeypatch, ["ADMIN"])
    try:
        sock = _open_stream(
            port,
            "/v1/kiosk-stream",
            headers={"Origin": ORIGIN},
        )
        try:
            buf = bytearray()
            headers = _read_stream_until(sock, b"\r\n\r\n", 1, buf)
            assert b"200 OK" in headers
            assert b"Access-Control-Allow-Origin: " + ORIGIN.encode() in headers
            assert b"multipart/x-mixed-replace" in headers
            assert b"--presensi-frame" not in headers
            assert preview.has_kiosk_stream_consumer() is True
            preview.update_frame(np.zeros((240, 320, 3), dtype=np.uint8))
            first_frame = _read_stream_until(
                sock, b"--presensi-frame", 1, buf, deadline_s=2
            )
            assert first_frame.endswith(b"--presensi-frame")
            part_headers = _read_stream_until(sock, b"\r\n\r\n", 1, buf, deadline_s=2)
            assert b"Content-Type: image/jpeg" in part_headers
        finally:
            sock.close()
        bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/kiosk-stream",
            headers={"Host": "kiosk.sekolah.example"},
            method="GET",
        )
        with pytest.raises(urllib.error.HTTPError) as forbidden:
            urllib.request.urlopen(bad, timeout=2)
        assert forbidden.value.code == 403
    finally:
        preview.stop()


def test_kiosk_token_optional_but_enforced_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import numpy as np

    config = load_config(EXAMPLE_CONFIG)
    config = replace(
        config,
        preview=replace(
            config.preview, port=_free_port(), kiosk_stream_token="kios-token-1"
        ),
    )
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *_args, **_kwargs: FakeOperatorResponse(["ADMIN"]),
    )
    preview = LocalCameraPreview(config)
    preview.start()
    port = config.preview.port
    try:
        preview.update_frame(np.zeros((240, 320, 3), dtype=np.uint8))

        def _code(path: str) -> int:
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(
                        f"http://127.0.0.1:{port}{path}", method="GET"
                    ),
                    timeout=2,
                ) as response:
                    return int(response.status)
            except urllib.error.HTTPError as exc:
                return int(exc.code)

        # Tanpa token dan token salah: 401 (hint maupun stream).
        assert _code("/v1/kiosk-hint") == 401
        assert _code("/v1/kiosk-hint?token=salah") == 401
        assert _code("/v1/kiosk-stream") == 401
        assert _code("/v1/kiosk-stream?token=salah") == 401
        # Token benar: 200.
        assert _code("/v1/kiosk-hint?token=kios-token-1") == 200
        assert _code("/v1/kiosk-stream?token=kios-token-1") == 200
        # Konsumen bertoken tetap menandai stream agar buffer JPEG terisi.
        assert preview.has_kiosk_stream_consumer() is True
        assert preview.has_kiosk_hint_consumer() is True
    finally:
        preview.stop()


def test_kiosk_token_defaults_to_loopback_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_config(EXAMPLE_CONFIG)
    assert config.preview.kiosk_stream_token == ""


def test_kiosk_cors_allowlist_enforced_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regresi P1 keamanan: bila preview.kiosk_allowed_origins diisi, hanya
    origin dalam daftar yang menerima ACAO; preflight origin lain -> 403."""
    from presensi_edge_agent.config import load_config as _load

    config = _load(EXAMPLE_CONFIG)
    allowed = "https://presensi.sekolah.example"
    config = replace(
        config,
        preview=replace(
            config.preview, port=_free_port(), kiosk_allowed_origins=(allowed,)
        ),
    )
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *_args, **_kwargs: FakeOperatorResponse(["ADMIN"]),
    )
    preview = LocalCameraPreview(config)
    preview.start()
    try:
        preflight_ok = urllib.request.Request(
            f"http://127.0.0.1:{config.preview.port}/v1/kiosk-hint",
            headers={"Origin": allowed},
            method="OPTIONS",
        )
        with urllib.request.urlopen(preflight_ok, timeout=2) as response:
            assert response.status == 204
            assert response.headers.get("Access-Control-Allow-Origin") == allowed

        preflight_bad = urllib.request.Request(
            f"http://127.0.0.1:{config.preview.port}/v1/kiosk-hint",
            headers={"Origin": ORIGIN},
            method="OPTIONS",
        )
        with pytest.raises(urllib.error.HTTPError) as forbidden:
            urllib.request.urlopen(preflight_bad, timeout=2)
        assert forbidden.value.code == 403

        with urllib.request.urlopen(
            urllib.request.Request(
                f"http://127.0.0.1:{config.preview.port}/v1/kiosk-hint",
                headers={"Origin": ORIGIN},
                method="GET",
            ),
            timeout=2,
        ) as hint_bad:
            assert hint_bad.status == 200
            assert hint_bad.headers.get("Access-Control-Allow-Origin") is None
    finally:
        preview.stop()


@pytest.mark.parametrize("mode", ["count_change", "identity_replacement", "unchanged"])
def test_calibration_refresh_keeps_only_samples_of_current_gallery(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    preview, port, token = _start_preview(monkeypatch, ["ADMIN"])
    first = UUID("33000000-0000-4000-8000-000000000003")
    second = UUID("33000000-0000-4000-8000-000000000004")
    first_roster = ((first, "Synthetic 1"),)
    try:
        preview.update_status(camera_open=True, session_active=True)
        preview.update_calibration_students(first_roster, gallery_identity_count=1)
        for phase in ("genuine", "impostor"):
            payload: dict[str, object] = {"phase": phase}
            if phase == "genuine":
                payload["student_id"] = str(first)
            assert (
                _request(
                    port,
                    "/v1/calibration-sample",
                    method="POST",
                    token=token,
                    payload=payload,
                ).status
                == 202
            )
            preview.complete_calibration_sample(
                top1_similarity=0.8,
                top1_top2_margin=0.1,
                expected_identity_match=True if phase == "genuine" else None,
            )
        assert (
            _request(
                port,
                "/v1/calibration-sample",
                method="POST",
                token=token,
                payload={"phase": "impostor"},
            ).status
            == 202
        )

        second_roster = ((second, "Synthetic 2"),)
        roster = {
            "count_change": first_roster + second_roster,
            "identity_replacement": second_roster,
            "unchanged": ((first, "Synthetic 1 renamed"),),
        }[mode]
        preview.update_calibration_students(roster, gallery_identity_count=len(roster))

        status = json.loads(_request(port, "/v1/status", token=token).read())
        calibration = status["calibration"]
        unchanged = mode == "unchanged"
        assert calibration["sample_pending"] is unchanged
        assert calibration["genuine"]["sample_count"] == int(unchanged)
        assert calibration["impostor"]["sample_count"] == int(unchanged)
        assert calibration["last_result"]["result"] == (
            "pending" if unchanged else "cancelled"
        )
    finally:
        preview.stop()


def test_explicit_camera_test_lease_suppresses_attendance_only_until_last_viewer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = UUID(int=1234)
    preview, port, legacy = _start_preview(monkeypatch, ["ADMIN"], device_id=device)
    path = "/v1/session?purpose=camera-preview"

    def test_request(expected_device: str | None) -> HTTPResponse:
        headers = {
            "Origin": ORIGIN,
            "Authorization": "Bearer synthetic-operator-token",
        }
        if expected_device is not None:
            headers["X-Presensi-Preview-Device-ID"] = expected_device
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            headers=headers,
            method="POST",
        )
        return cast(HTTPResponse, urllib.request.urlopen(req, timeout=2))

    def open_test() -> str:
        with test_request(str(device)) as response:
            assert response.status == 201
            assert response.headers["Access-Control-Allow-Origin"] == ORIGIN
            result = json.load(response)
            assert result["attendance_suppressed"] is True
            return str(result["preview_token"])

    try:
        with _request(port, path, method="OPTIONS") as response:
            assert response.status == 204
            assert response.headers["Access-Control-Allow-Origin"] == ORIGIN
            assert (
                "X-Presensi-Preview-Device-ID"
                in response.headers["Access-Control-Allow-Headers"]
            )
        for expected, status, reason in (
            (None, 400, "preview_device_required"),
            ("not-a-uuid", 400, "invalid_preview_device_id"),
            (str(UUID(int=5678)), 409, "preview_device_mismatch"),
        ):
            with pytest.raises(urllib.error.HTTPError) as rejected:
                test_request(expected)
            assert rejected.value.code == status
            assert json.load(rejected.value)["error"] == reason
            assert preview.status()["attendance_suppressed"] is False
        with pytest.raises(urllib.error.HTTPError) as unauthorized:
            _request(port, path, method="POST")
        assert unauthorized.value.code == 401
        assert preview.status()["attendance_suppressed"] is False
        preview.update_status(
            camera_open=True, session_active=True, display_name="Synthetic Student"
        )
        preview.update_attendance_result("pending")
        first = open_test()
        second = open_test()
        status = json.loads(_request(port, "/v1/status", token=first).read())
        assert status["attendance_suppressed"] is True
        assert status["recognition_state"] == "diagnostic_only"
        assert status["display_name"] is None
        assert status["attendance_result"] is None
        assert "calibration" not in status
        assert preview.kiosk_hint()["attendance_result"] is None
        _request(port, "/v1/session", method="DELETE", token=first).close()
        assert preview.status()["attendance_suppressed"] is True
        with preview._lock:
            preview._sessions[second] = time.monotonic() - 1
        status = json.loads(_request(port, "/v1/status", token=legacy).read())
        assert status["attendance_suppressed"] is False
        assert preview.has_active_viewer() is True
    finally:
        preview.stop()


@pytest.mark.parametrize("end", ["revoke", "expire"])
def test_late_stream_renewal_never_revives_camera_test_token(end: str) -> None:
    preview = LocalCameraPreview(load_config(EXAMPLE_CONFIG))
    token = "synthetic-test-lease"
    preview._open_session(token, camera_test=True)
    assert preview._renew_session(token)
    assert preview.status()["attendance_suppressed"] is True

    # The stream was authorized and is now writing a frame outside the lock.
    if end == "revoke":
        preview._close_session(token)
    else:
        with preview._lock:
            preview._sessions[token] = time.monotonic() - 1
    # This is the same renewal invoked after the socket write completes.
    assert not preview._renew_session(token)
    assert token not in preview._sessions
    assert preview.status()["attendance_suppressed"] is False
    assert not preview.has_active_viewer()


def test_renewal_at_expiry_boundary_keeps_test_purpose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview = LocalCameraPreview(load_config(EXAMPLE_CONFIG))
    token = "synthetic-test-lease"
    preview._open_session(token, camera_test=True)
    boundary = preview._sessions[token]
    clock = iter([boundary - 0.001, boundary + 0.001])
    with monkeypatch.context() as controls:
        controls.setattr(time, "monotonic", lambda: next(clock, boundary + 0.001))
        assert preview._renew_session(token)
        assert preview.status()["attendance_suppressed"] is True
