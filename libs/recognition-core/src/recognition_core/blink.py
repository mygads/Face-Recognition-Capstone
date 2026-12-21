"""Additional evidence against still photos for supervised web bursts only."""

from __future__ import annotations

import hashlib
import importlib
import math
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from recognition_core.domain import FaceDetection

_TASK_HASH = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
Eyes = tuple[float, float]


def blink_pattern(
    before: Eyes | None, during: Eyes | None, after: Eyes | None, closed_ratio: float
) -> bool:
    """Require a bilateral dip relative to *both* open samples. No gaze test."""
    if not before or not during or not after or not 0 < closed_ratio < 1:
        return False
    return all(
        math.isfinite(a)
        and math.isfinite(b)
        and math.isfinite(c)
        and 0 <= b < min(a, c) * closed_ratio
        for a, b, c in zip(before, during, after, strict=True)
    )


class EyeMeter:
    """One CPU interpreter per worker. Read the existing pinned mesh asset."""

    def __init__(self, task: Path) -> None:
        if hashlib.sha256(task.read_bytes()).hexdigest() != _TASK_HASH:
            raise ValueError("Unrecognized face landmark asset.")
        interpreter = importlib.import_module("ai_edge_litert.interpreter").Interpreter
        with ZipFile(task) as archive:
            weights = archive.read("face_landmarks_detector.tflite")
        self._model = interpreter(model_content=weights, num_threads=1)
        self._model.allocate_tensors()
        self._input = self._model.get_input_details()[0]["index"]
        self._outputs = [out["index"] for out in self._model.get_output_details()]
        self._np = importlib.import_module("numpy")
        self._cv = importlib.import_module("cv2")

    def __call__(self, image: Any, face: FaceDetection) -> Eyes | None:
        cv, np = self._cv, self._np
        box = face.box
        x, y = box.x + box.width / 2, box.y + box.height / 2
        scale = 256 / (max(box.width, box.height) * 1.35)
        affine = np.float32([[scale, 0, 128 - x * scale], [0, scale, 128 - y * scale]])
        tile = cv.warpAffine(image, affine, (256, 256))
        pixels = cv.cvtColor(tile, cv.COLOR_BGR2RGB).astype(np.float32) / 255
        self._model.set_tensor(self._input, pixels[None])
        self._model.invoke()
        points, presence, _ = (self._model.get_tensor(k) for k in self._outputs)
        if not np.isfinite(points).all() or not presence.item() > 0:
            return None
        xy = points.reshape(478, 3)[:, :2]

        def distance(i: int, j: int) -> float:
            return float(np.linalg.norm(xy[i] - xy[j]))

        a, b = distance(33, 133), distance(362, 263)
        if not a or not b:
            return None
        return distance(159, 145) / a, distance(386, 374) / b
