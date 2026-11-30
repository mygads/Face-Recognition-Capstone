from __future__ import annotations

import hashlib
import importlib.util
import io
import sys
from pathlib import Path

import pytest
from pytest import MonkeyPatch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "download_face_models.py"
SPEC = importlib.util.spec_from_file_location("presensi_download_face_models", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
download_models = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = download_models
SPEC.loader.exec_module(download_models)


def test_model_check_requires_matching_size_and_checksum(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    payload = b"synthetic model bytes"
    asset = download_models.ModelAsset(
        filename="model.onnx",
        url="https://models.example.test/model.onnx",
        sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
    )
    monkeypatch.setattr(download_models, "ASSETS", (asset,))

    assert download_models.assets_are_verified(tmp_path) is False
    (tmp_path / asset.filename).write_bytes(payload)
    assert download_models.assets_are_verified(tmp_path) is True
    (tmp_path / asset.filename).write_bytes(b"corrupt")
    assert download_models.assets_are_verified(tmp_path) is False


def test_interrupted_overlap_cannot_modify_another_verified_asset(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    valid = b"synthetic model ABC"
    invalid = b"synthetic model XYZ"
    asset = download_models.ModelAsset(
        filename="model.onnx",
        url="https://models.example.test/model.onnx",
        sha256=hashlib.sha256(valid).hexdigest(),
        size_bytes=len(valid),
    )
    destination = tmp_path / asset.filename

    class OverlappingFailedTransfer(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            if self.tell() == 0:
                # This attempt has already opened its staging file. Pause it
                # as another launch completes, then return its bad response.
                assert download_models.provision_asset(asset, tmp_path) == destination
                assert destination.read_bytes() == valid
            return super().read(size)

    responses = iter((OverlappingFailedTransfer(invalid), io.BytesIO(valid)))
    monkeypatch.setattr(
        download_models.urllib.request, "urlopen", lambda *_args, **_kw: next(responses)
    )
    monkeypatch.setattr(download_models, "ASSETS", (asset,))

    with pytest.raises(ValueError, match="Checksum/size mismatch"):
        download_models.provision_asset(asset, tmp_path)

    assert destination.read_bytes() == valid
    assert download_models.assets_are_verified(tmp_path)
    assert list(tmp_path.iterdir()) == [destination]


def test_failed_size_validation_does_not_publish(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    valid = b"pinned expected length"
    asset = download_models.ModelAsset(
        filename="model.onnx",
        url="https://models.example.test/model.onnx",
        sha256=hashlib.sha256(valid).hexdigest(),
        size_bytes=len(valid),
    )
    monkeypatch.setattr(
        download_models.urllib.request,
        "urlopen",
        lambda *_args, **_kw: io.BytesIO(valid + b"extra"),
    )

    with pytest.raises(ValueError, match="Checksum/size mismatch"):
        download_models.provision_asset(asset, tmp_path)

    assert not list(tmp_path.iterdir())
