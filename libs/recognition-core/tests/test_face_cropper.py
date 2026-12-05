"""Use only synthetic pixels: assert detector crop boundaries and failure."""

import pytest

from recognition_core.domain import BoundingBox, FaceDetection
from recognition_core.opencv_models import OpenCVFaceCropper


def test_crop_preserves_unwarped_color_pixels() -> None:
    np = pytest.importorskip("numpy")
    frame = np.arange(8 * 10 * 3, dtype=np.uint8).reshape(8, 10, 3)
    face = FaceDetection(box=BoundingBox(1.2, 2.2, 4.4, 3.4), confidence=0.95)
    crop = OpenCVFaceCropper().align(frame, face)
    assert np.array_equal(crop, frame[2:6, 1:6])


def test_crop_clips_and_refuses_empty_area() -> None:
    np = pytest.importorskip("numpy")
    frame = np.zeros((8, 10, 3), dtype=np.uint8)
    crop = OpenCVFaceCropper().align(
        frame, FaceDetection(box=BoundingBox(8, 6, 8, 8), confidence=0.95)
    )
    assert np.asarray(crop).shape == (2, 2, 3)
    with pytest.raises(ValueError, match="empty"):
        OpenCVFaceCropper().align(
            frame, FaceDetection(box=BoundingBox(12, 10, 2, 2), confidence=0.95)
        )
