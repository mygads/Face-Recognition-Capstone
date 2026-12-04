"""Immutable exact gallery matrix for a single pinned roster revision.

Float64 preserves the existing numeric policy. Grouped maxima preserve the
distinct-student margin contract; no approximate search or prediction cache.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from recognition_core.domain import CandidateMatch, FaceEmbedding, GalleryEntry


class PreparedExactMatcher:
    def __init__(self, gallery: tuple[GalleryEntry, ...]) -> None:
        import numpy as np

        if not gallery:
            raise ValueError("An empty gallery cannot be prepared.")
        self._gallery = gallery
        first = gallery[0].embedding
        self._model = first.model_name, first.model_version
        self._dimension = len(first.values)
        if any(
            (entry.embedding.model_name, entry.embedding.model_version) != self._model
            or len(entry.embedding.values) != self._dimension
            for entry in gallery
        ):
            raise ValueError("Incompatible gallery embeddings.")
        matrix = np.asarray(
            [entry.embedding.values for entry in gallery], dtype=np.float64
        )
        norms = np.linalg.norm(matrix, axis=1)
        if not bool(np.all(np.isfinite(matrix))) or bool(np.any(norms <= 0)):
            raise ValueError("Invalid gallery embeddings.")
        self._matrix = matrix / norms[:, None]
        self._matrix.flags.writeable = False
        self._students: tuple[UUID, ...] = tuple(
            sorted({entry.student_id for entry in gallery})
        )
        positions = {student: index for index, student in enumerate(self._students)}
        self._groups = np.asarray(
            [positions[entry.student_id] for entry in gallery], dtype=np.intp
        )
        self._groups.flags.writeable = False

    def match(
        self, probe: FaceEmbedding, gallery: Sequence[GalleryEntry], *, limit: int = 2
    ) -> tuple[CandidateMatch, ...]:
        import numpy as np

        if gallery is not self._gallery:
            raise ValueError("Prepared gallery revision does not match.")
        if (
            limit < 1
            or (probe.model_name, probe.model_version) != self._model
            or len(probe.values) != self._dimension
        ):
            raise ValueError("Incompatible probe or candidate limit.")
        vector = np.asarray(probe.values, dtype=np.float64)
        norm = float(np.linalg.norm(vector))
        if not bool(np.all(np.isfinite(vector))) or norm <= 0:
            raise ValueError("Invalid probe.")
        scores = np.clip(self._matrix @ (vector / norm), -1.0, 1.0)
        maxima: Any = np.full(len(self._students), -np.inf, dtype=np.float64)
        np.maximum.at(maxima, self._groups, scores)
        # Student UUIDs are already ascending. Stable NumPy sorting preserves
        # the original exact tie-break without thousands of Python key calls.
        ranked = np.argsort(-maxima, kind="stable")
        return tuple(
            CandidateMatch(
                student_id=self._students[int(i)], similarity=float(maxima[int(i)])
            )
            for i in ranked[:limit]
        )
