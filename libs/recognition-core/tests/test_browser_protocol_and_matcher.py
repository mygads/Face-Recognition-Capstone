from __future__ import annotations

from uuid import UUID

import pytest

from recognition_core.browser_protocol import (
    pack_frames,
    pack_internal,
    unpack_frames,
    unpack_internal,
)
from recognition_core.domain import FaceEmbedding, GalleryEntry
from recognition_core.matching import CosineSimilarityMatcher
from recognition_core.prepared_matching import PreparedExactMatcher


def _embedding(values: tuple[float, ...]) -> FaceEmbedding:
    return FaceEmbedding(
        values=values, model_name="synthetic", model_version="v1", normalized=True
    )


def test_binary_roundtrip_and_reject_malformed() -> None:
    frames = tuple(b"\xff\xd8" + bytes([i]) + b"\xff\xd9" for i in range(3))
    assert unpack_frames(pack_frames(frames)) == frames
    assert unpack_internal(pack_internal({"revision": "synthetic"}, frames)) == (
        {"revision": "synthetic"},
        frames,
    )
    for body in (b"", pack_frames(frames) + b"x", pack_frames(frames)[:-1]):
        with pytest.raises(ValueError):
            unpack_frames(body)
    with pytest.raises(ValueError):
        pack_frames((frames[0], frames[0], frames[1]))


def test_prepared_exact_distinct_rank_and_ties() -> None:
    pytest.importorskip("numpy")
    a, b, c = (UUID(int=i) for i in range(1, 4))
    gallery = (
        GalleryEntry(a, _embedding((1.0, 0.0, 0.0))),
        GalleryEntry(a, _embedding((0.0, 1.0, 0.0))),
        GalleryEntry(b, _embedding((0.0, 1.0, 0.0))),
        GalleryEntry(c, _embedding((0.0, 0.0, 1.0))),
    )
    matcher = PreparedExactMatcher(gallery)
    for probe in (
        _embedding((1.0, 0.0, 0.0)),
        _embedding((0.0, 1.0, 0.0)),
        _embedding((0.0, 0.0, 1.0)),
    ):
        reference = CosineSimilarityMatcher().match(probe, gallery, limit=len(gallery))
        unique = {}
        for entry in reference:
            unique.setdefault(entry.student_id, entry.similarity)
        expected = list(unique.items())[:2]
        actual = matcher.match(probe, gallery, limit=2)
        assert [entry.student_id for entry in actual] == [
            student for student, _ in expected
        ]
        assert [entry.similarity for entry in actual] == pytest.approx(
            [score for _, score in expected], abs=1e-12
        )
    with pytest.raises(ValueError):
        matcher.match(_embedding((1.0, 0.0, 0.0)), tuple(reversed(gallery)))


def test_prepared_school_size_gallery_matches_reference_with_ties() -> None:
    np = pytest.importorskip("numpy")
    rng = np.random.default_rng(1234)
    vectors = rng.normal(size=(6000, 8))
    vectors[0] = vectors[1] = vectors[2] = np.array([1.0] + [0.0] * 7)
    gallery = tuple(
        GalleryEntry(UUID(int=(index // 2) + 1), _embedding(tuple(row)))
        for index, row in enumerate(vectors)
    )
    probe = _embedding((1.0,) + (0.0,) * 7)
    reference = CosineSimilarityMatcher().match(probe, gallery, limit=len(gallery))
    distinct: dict[UUID, float] = {}
    for match in reference:
        distinct.setdefault(match.student_id, match.similarity)
    actual = PreparedExactMatcher(gallery).match(probe, gallery, limit=10)
    assert [item.student_id for item in actual] == list(distinct)[:10]
    assert [item.similarity for item in actual] == pytest.approx(
        list(distinct.values())[:10], abs=1e-12
    )
