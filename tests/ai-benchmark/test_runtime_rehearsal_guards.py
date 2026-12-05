"""Validate rehearsal preconditions without model weights or a network."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from model_runtime_smoke import ASSETS, verified_path
from network_transport_qa import client, serve


def test_model_hash_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    name = "synthetic.onnx"
    expected = b"synthetic model placeholder"
    monkeypatch.setitem(
        ASSETS, name, (len(expected), hashlib.sha256(expected).hexdigest())
    )
    path = tmp_path / name
    path.write_bytes(expected)
    assert verified_path(tmp_path, name) == path
    path.write_bytes(b"x" * len(expected))
    with pytest.raises(ValueError, match="digest"):
        verified_path(tmp_path, name)


def test_transport_rejects_unbounded_inputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="station"):
        client(18791, tmp_path / "unused.pem", [17], 1, 128)
    with pytest.raises(ValueError, match="request count"):
        client(18791, tmp_path / "unused.pem", [1], 21, 128)
    with pytest.raises(ValueError, match="lifetime"):
        serve(tmp_path, 18791, 301)
    (tmp_path / "key.pem").write_bytes(b"existing")
    with pytest.raises(ValueError, match="fresh"):
        serve(tmp_path, 18791, 10)
