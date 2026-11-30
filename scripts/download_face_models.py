from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "models" / "weights"


@dataclass(frozen=True, slots=True)
class ModelAsset:
    filename: str
    url: str
    sha256: str
    size_bytes: int


ASSETS = (
    ModelAsset(
        filename="face_detection_yunet_2023mar.onnx",
        url=(
            "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
            "models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
        ),
        sha256="8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
        size_bytes=232_589,
    ),
    ModelAsset(
        filename="face_recognition_sface_2021dec.onnx",
        url=(
            "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
            "models/face_recognition_sface/face_recognition_sface_2021dec.onnx"
        ),
        sha256="0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
        size_bytes=38_696_353,
    ),
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def provision_asset(asset: ModelAsset, directory: Path) -> Path:
    destination = directory / asset.filename
    directory.mkdir(parents=True, exist_ok=True)
    if (
        destination.is_file()
        and destination.stat().st_size == asset.size_bytes
        and sha256_file(destination) == asset.sha256
    ):
        print(f"Verified existing {destination}")
        return destination

    digest = hashlib.sha256()
    size = 0
    request = urllib.request.Request(
        asset.url,
        headers={"User-Agent": "presensi-face-recognition-model-provisioner/1.0"},
    )
    # Use a private staging directory per invocation. Another retry cannot
    # accidentally keep writing the inode that this invocation has published.
    with tempfile.TemporaryDirectory(
        dir=directory, prefix=f".{asset.filename}.staged-"
    ) as staged:
        partial = Path(staged) / "download"
        with (
            urllib.request.urlopen(request, timeout=120) as response,
            partial.open("xb") as output,
        ):
            while block := response.read(1024 * 1024):
                size += len(block)
                if size > asset.size_bytes:
                    break
                output.write(block)
                digest.update(block)
            if size != asset.size_bytes or digest.hexdigest() != asset.sha256:
                raise ValueError(
                    f"Checksum/size mismatch for {asset.filename}; "
                    "the partial file will be removed."
                )
            output.flush()
            os.fsync(output.fileno())
        os.replace(partial, destination)

    print(f"Downloaded and verified {destination} ({size:,} bytes)")
    print(f"SHA-256: {asset.sha256}")
    return destination


def assets_are_verified(directory: Path) -> bool:
    """Return true only when every pinned model file is present and intact."""
    valid = True
    for asset in ASSETS:
        path = directory / asset.filename
        if not path.is_file():
            print(f"Missing model asset: {path}")
            valid = False
        elif (
            path.stat().st_size != asset.size_bytes or sha256_file(path) != asset.sha256
        ):
            print(f"Model asset failed checksum/size verification: {path}")
            valid = False
    return valid


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Download checksum-pinned OpenCV Zoo YuNet and SFace models."
    )
    parser.add_argument(
        "--directory",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Destination directory (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify all pinned files without downloading",
    )
    args = parser.parse_args(argv)

    if args.check:
        return 0 if assets_are_verified(args.directory) else 2

    try:
        for asset in ASSETS:
            provision_asset(asset, args.directory)
    except (OSError, ValueError) as exc:
        print(f"Model download failed: {exc}", file=sys.stderr)
        return 1

    print(
        "SFace is provisioned for local evaluation. Review docs/models.md and "
        "obtain institutional clearance before production use."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
