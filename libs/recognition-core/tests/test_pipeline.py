from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from recognition_core.domain import (
    BoundingBox,
    CandidateMatch,
    FaceDetection,
    FaceEmbedding,
    FaceQuality,
    FrameObservation,
    LivenessDecision,
    RecognitionDecision,
    TrackDecision,
)
from recognition_core.liveness import LivenessConfig
from recognition_core.pipeline import RecognitionPipeline
from recognition_core.temporal import (
    MultiFrameDecisionEngine,
    TemporalDecisionConfig,
)
from recognition_core.testing import (
    FakeFaceAligner,
    FakeFaceDetector,
    FakeFaceEmbedder,
    FakeFaceQualityAssessor,
    FakeLivenessModel,
    FakeMatcher,
    FakePreprocessor,
    FakeTemporalDecisionEngine,
    any_frame,
    dummy_gallery_entry,
)

TEACHER_TRACK = "track-17"
STUDENT_ID = UUID(int=77)
SWITCH_PERSON_A = UUID(int=101)
SWITCH_PERSON_B = UUID(int=202)


def test_pipeline_invokes_stages_in_order_and_delegates_temporal_decision() -> None:
    calls: list[str] = []
    face = FaceDetection(
        box=BoundingBox(10, 20, 80, 90),
        confidence=0.99,
        landmarks=((30, 45), (65, 45), (48, 60), (35, 82), (62, 82)),
    )
    quality = FaceQuality(score=0.95, acceptable=True, signals=(("blur", 0.02),))
    live = LivenessDecision(state="live", live_score=0.98)
    embedding = FaceEmbedding(
        values=(0.6, 0.8),
        model_name="fake-embedder",
        model_version="test",
        normalized=True,
    )
    match = CandidateMatch(student_id=STUDENT_ID, similarity=0.83)
    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="accepted",
        decision=RecognitionDecision(
            outcome="matched",
            student_id=STUDENT_ID,
            confidence=0.93,
            margin=0.22,
            liveness_score=0.98,
        ),
        observation_count=3,
    )
    temporal = FakeTemporalDecisionEngine(calls, decision)
    matcher = FakeMatcher(calls, (match,))
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face,)),
        quality_assessor=FakeFaceQualityAssessor(calls, quality),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(
            enabled=True,
            required=True,
            min_live_score=0.6,
        ),
        liveness_model=FakeLivenessModel(calls, live),
        embedder=FakeFaceEmbedder(calls, embedding),
        matcher=matcher,
        temporal_decision=temporal,
    )
    gallery = (dummy_gallery_entry(STUDENT_ID, embedding),)
    observation = FrameObservation(
        track_id=TEACHER_TRACK,
        captured_at=datetime.now(UTC),
    )
    timings: list[tuple[str, float]] = []

    result = pipeline.process(
        any_frame(),
        gallery,
        observation,
        timing_observer=lambda stage, elapsed: timings.append((stage, elapsed)),
    )

    assert result == decision
    assert calls == [
        "sample",
        "preprocess",
        "detect",
        "quality",
        "align",
        "liveness",
        "embed",
        "match",
        "temporal",
    ]
    assert matcher.probe == embedding
    assert matcher.gallery == gallery
    assert temporal.observation == observation
    assert temporal.matches == (match,)
    assert temporal.quality == quality
    assert temporal.liveness == LivenessDecision(
        state="live",
        live_score=0.98,
        required=True,
        passed=True,
    )
    assert [stage for stage, _ in timings] == [
        "temporal_sampling",
        "preprocess",
        "detect",
        "face_selection",
        "quality",
        "align",
        "liveness",
        "embed",
        "match",
        "temporal_decision",
    ]
    assert all(elapsed >= 0 for _, elapsed in timings)


def test_quality_rejection_stops_alignment_and_embedding() -> None:
    calls: list[str] = []
    face = FaceDetection(box=BoundingBox(0, 0, 20, 20), confidence=0.9)
    quality = FaceQuality(
        score=0.2,
        acceptable=False,
        reason_codes=("face_too_small",),
    )
    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="retry_frontal",
        decision=RecognitionDecision(outcome="retry", reason_code="face_too_small"),
        observation_count=1,
        needs_frontal_look=True,
    )
    temporal = FakeTemporalDecisionEngine(calls, decision)
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face,)),
        quality_assessor=FakeFaceQualityAssessor(calls, quality),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(
            enabled=True,
            required=True,
            min_live_score=0.6,
        ),
        liveness_model=FakeLivenessModel(calls, LivenessDecision(state="live")),
        embedder=FakeFaceEmbedder(
            calls,
            FaceEmbedding((1.0,), "fake-embedder", "test", True),
        ),
        matcher=FakeMatcher(calls, ()),
        temporal_decision=temporal,
    )

    result = pipeline.process(
        any_frame(),
        (),
        FrameObservation(TEACHER_TRACK, datetime.now(UTC)),
    )

    assert result == decision
    assert calls == ["sample", "preprocess", "detect", "quality", "temporal"]
    assert temporal.quality is not None
    assert temporal.quality.reason_codes == ("face_too_small",)
    assert temporal.liveness == LivenessDecision(
        state="inconclusive",
        reason_code="quality_rejected",
        required=True,
        passed=False,
    )


def test_spoof_liveness_stops_embedding_and_matching() -> None:
    calls: list[str] = []
    face = FaceDetection(box=BoundingBox(0, 0, 30, 30), confidence=0.95)
    quality = FaceQuality(score=0.9, acceptable=True)
    spoof = LivenessDecision(state="spoof", live_score=0.01)
    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="rejected",
        decision=RecognitionDecision(outcome="no_match", reason_code="spoof"),
        observation_count=1,
    )
    temporal = FakeTemporalDecisionEngine(calls, decision)
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face,)),
        quality_assessor=FakeFaceQualityAssessor(calls, quality),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(
            enabled=True,
            required=True,
            min_live_score=0.6,
        ),
        liveness_model=FakeLivenessModel(calls, spoof),
        embedder=FakeFaceEmbedder(
            calls,
            FaceEmbedding((1.0,), "fake-embedder", "test", True),
        ),
        matcher=FakeMatcher(calls, ()),
        temporal_decision=temporal,
    )

    pipeline.process(
        any_frame(), (), FrameObservation(TEACHER_TRACK, datetime.now(UTC))
    )

    assert calls == [
        "sample",
        "preprocess",
        "detect",
        "quality",
        "align",
        "liveness",
        "temporal",
    ]
    assert temporal.liveness == LivenessDecision(
        state="spoof",
        live_score=0.01,
        reason_code="liveness_rejected",
        required=True,
        passed=False,
    )


def test_required_low_liveness_score_cannot_be_bypassed_by_temporal_engine() -> None:
    calls: list[str] = []
    face = FaceDetection(box=BoundingBox(0, 0, 30, 30), confidence=0.95)
    quality = FaceQuality(score=0.9, acceptable=True)
    accepted = TrackDecision(
        track_id=TEACHER_TRACK,
        state="accepted",
        decision=RecognitionDecision(
            outcome="matched",
            student_id=STUDENT_ID,
            confidence=0.95,
        ),
        observation_count=1,
    )
    temporal = FakeTemporalDecisionEngine(calls, accepted)
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face,)),
        quality_assessor=FakeFaceQualityAssessor(calls, quality),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(
            enabled=True,
            required=True,
            min_live_score=0.75,
        ),
        liveness_model=FakeLivenessModel(
            calls,
            LivenessDecision(state="live", live_score=0.74),
        ),
        embedder=FakeFaceEmbedder(
            calls,
            FaceEmbedding((1.0,), "fake-embedder", "test", True),
        ),
        matcher=FakeMatcher(calls, ()),
        temporal_decision=temporal,
    )

    result = pipeline.process(
        any_frame(), (), FrameObservation(TEACHER_TRACK, datetime.now(UTC))
    )

    assert result.state == "rejected"
    assert result.status == "REJECTED"
    assert result.decision.outcome == "no_match"
    assert result.decision.student_id is None
    assert result.decision.liveness_score == 0.74
    assert result.decision.reason_code == "liveness_below_threshold"
    assert "embed" not in calls
    assert "match" not in calls


def test_disabled_liveness_is_explicit_and_skips_model_inference() -> None:
    calls: list[str] = []
    face = FaceDetection(box=BoundingBox(0, 0, 30, 30), confidence=0.95)
    quality = FaceQuality(score=0.9, acceptable=True)
    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="collecting",
        decision=RecognitionDecision(outcome="retry"),
        observation_count=1,
    )
    temporal = FakeTemporalDecisionEngine(calls, decision)
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face,)),
        quality_assessor=FakeFaceQualityAssessor(calls, quality),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(enabled=False, required=False),
        liveness_model=None,
        embedder=FakeFaceEmbedder(
            calls,
            FaceEmbedding((1.0,), "fake-embedder", "test", True),
        ),
        matcher=FakeMatcher(calls, ()),
        temporal_decision=temporal,
    )

    pipeline.process(
        any_frame(), (), FrameObservation(TEACHER_TRACK, datetime.now(UTC))
    )

    assert calls == [
        "sample",
        "preprocess",
        "detect",
        "quality",
        "align",
        "embed",
        "match",
        "temporal",
    ]
    assert temporal.liveness == LivenessDecision(
        state="disabled",
        reason_code="liveness_disabled",
        required=False,
    )


def test_multiple_faces_skip_quality_and_request_temporal_handling() -> None:
    calls: list[str] = []
    face = FaceDetection(box=BoundingBox(0, 0, 20, 20), confidence=0.9)
    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="retry_frontal",
        decision=RecognitionDecision(outcome="retry", reason_code="multiple_faces"),
        observation_count=1,
        needs_frontal_look=True,
    )
    temporal = FakeTemporalDecisionEngine(calls, decision)
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face, face)),
        quality_assessor=FakeFaceQualityAssessor(
            calls,
            FaceQuality(score=0.9, acceptable=True),
        ),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(
            enabled=True,
            required=True,
            min_live_score=0.6,
        ),
        liveness_model=FakeLivenessModel(calls, LivenessDecision(state="live")),
        embedder=FakeFaceEmbedder(
            calls,
            FaceEmbedding((1.0,), "fake-embedder", "test", True),
        ),
        matcher=FakeMatcher(calls, ()),
        temporal_decision=temporal,
    )

    pipeline.process(
        any_frame(), (), FrameObservation(TEACHER_TRACK, datetime.now(UTC))
    )

    assert calls == ["sample", "preprocess", "detect", "temporal"]
    assert temporal.quality is not None
    assert temporal.quality.reason_codes == ("multiple_faces",)


def test_pipeline_matches_only_the_clearly_dominant_foreground_face() -> None:
    calls: list[str] = []
    foreground = FaceDetection(box=BoundingBox(120, 70, 220, 250), confidence=0.98)
    background = FaceDetection(box=BoundingBox(520, 50, 52, 64), confidence=0.95)

    class SelectedFaceQualityAssessor:
        min_face_pixels = 80

        def __init__(self) -> None:
            self.assessed: list[FaceDetection] = []

        def assess(self, _frame: object, detection: FaceDetection) -> FaceQuality:
            self.assessed.append(detection)
            calls.append("quality")
            return FaceQuality(score=0.95, acceptable=True)

    assessor = SelectedFaceQualityAssessor()
    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="collecting",
        decision=RecognitionDecision(outcome="retry", reason_code="awaiting_consensus"),
        observation_count=1,
    )
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (foreground, background)),
        quality_assessor=assessor,
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(enabled=False, required=False),
        liveness_model=None,
        embedder=FakeFaceEmbedder(
            calls, FaceEmbedding((1.0,), "fake-embedder", "test", True)
        ),
        matcher=FakeMatcher(calls, ()),
        temporal_decision=FakeTemporalDecisionEngine(calls, decision),
    )

    result = pipeline.process(
        any_frame(), (), FrameObservation(TEACHER_TRACK, datetime.now(UTC))
    )

    assert result == decision
    assert assessor.assessed == [foreground]
    assert "align" in calls
    assert "embed" in calls


def test_pipeline_resets_temporal_track_when_selected_face_jumps_to_new_target() -> (
    None
):
    calls: list[str] = []
    moving_faces = [
        FaceDetection(BoundingBox(70, 70, 210, 240), 0.98),
        FaceDetection(BoundingBox(420, 70, 210, 240), 0.98),
    ]

    class MovingDetector:
        def __init__(self) -> None:
            self.index = 0

        def detect(self, _frame: object) -> tuple[FaceDetection, ...]:
            calls.append("detect")
            face = moving_faces[self.index]
            self.index += 1
            return (face,)

    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="collecting",
        decision=RecognitionDecision(outcome="retry", reason_code="awaiting_consensus"),
        observation_count=1,
    )
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=MovingDetector(),
        quality_assessor=FakeFaceQualityAssessor(
            calls, FaceQuality(score=0.9, acceptable=True)
        ),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(enabled=False, required=False),
        liveness_model=None,
        embedder=FakeFaceEmbedder(
            calls, FaceEmbedding((1.0,), "fake-embedder", "test", True)
        ),
        matcher=FakeMatcher(calls, ()),
        temporal_decision=FakeTemporalDecisionEngine(calls, decision),
    )
    frame = type("Frame", (), {"shape": (480, 640, 3)})()

    pipeline.process(frame, (), FrameObservation(TEACHER_TRACK, datetime.now(UTC)))
    pipeline.process(
        frame,
        (),
        FrameObservation(
            TEACHER_TRACK, datetime.now(UTC) + timedelta(milliseconds=500)
        ),
    )

    assert calls.count("reset") == 1


def test_pipeline_sampling_skips_before_preprocess_and_model_work() -> None:
    calls: list[str] = []
    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="collecting",
        decision=RecognitionDecision(outcome="retry", reason_code="awaiting_consensus"),
        observation_count=0,
    )
    temporal = FakeTemporalDecisionEngine(calls, decision)
    temporal.sample_result = False
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, ()),
        quality_assessor=FakeFaceQualityAssessor(
            calls,
            FaceQuality(score=0.9, acceptable=True),
        ),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(
            enabled=True,
            required=True,
            min_live_score=0.6,
        ),
        liveness_model=FakeLivenessModel(calls, LivenessDecision(state="live")),
        embedder=FakeFaceEmbedder(
            calls,
            FaceEmbedding((1.0,), "fake-embedder", "test", True),
        ),
        matcher=FakeMatcher(calls, ()),
        temporal_decision=temporal,
    )

    result = pipeline.process(
        any_frame(), (), FrameObservation(TEACHER_TRACK, datetime.now(UTC))
    )

    assert result == decision
    assert calls == ["sample", "skip"]


def test_truncated_runner_up_triggers_wider_matcher_requery() -> None:
    calls: list[str] = []
    other_student = UUID(int=202)
    face = FaceDetection(box=BoundingBox(0, 0, 30, 30), confidence=0.95)
    quality = FaceQuality(score=0.9, acceptable=True)
    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="collecting",
        decision=RecognitionDecision(outcome="retry"),
        observation_count=1,
    )
    temporal = FakeTemporalDecisionEngine(calls, decision)
    embedding = FaceEmbedding((1.0,), "fake-embedder", "test", True)
    # First query with limit=2 returns two templates of the SAME student,
    # hiding the runner-up; the wider re-query must surface it.
    matcher = FakeMatcher(
        calls,
        (
            CandidateMatch(STUDENT_ID, 0.93),
            CandidateMatch(STUDENT_ID, 0.92),
            CandidateMatch(other_student, 0.35),
        ),
    )
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face,)),
        quality_assessor=FakeFaceQualityAssessor(calls, quality),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(enabled=False, required=False),
        liveness_model=None,
        embedder=FakeFaceEmbedder(calls, embedding),
        matcher=matcher,
        temporal_decision=temporal,
    )
    gallery = (
        dummy_gallery_entry(STUDENT_ID, embedding),
        dummy_gallery_entry(STUDENT_ID, embedding),
        dummy_gallery_entry(other_student, embedding),
    )

    pipeline.process(
        any_frame(), gallery, FrameObservation(TEACHER_TRACK, datetime.now(UTC))
    )

    assert calls.count("match") == 2
    assert len(temporal.matches) == 3
    assert {match.student_id for match in temporal.matches} == {
        STUDENT_ID,
        other_student,
    }


class _ScriptedMatcher:
    """Kandidat berbeda per frame: 3 frame orang A, lalu langsung orang B."""

    def __init__(self, per_frame: list[tuple[CandidateMatch, ...]]) -> None:
        self._per_frame = per_frame
        self.calls = 0

    def match(
        self,
        probe: FaceEmbedding,
        gallery: object,
        *,
        limit: int = 2,
    ) -> tuple[CandidateMatch, ...]:
        results = self._per_frame[min(self.calls, len(self._per_frame) - 1)]
        self.calls += 1
        return tuple(results)[:limit]


def _matches_for(student: UUID, other: UUID) -> tuple[CandidateMatch, ...]:
    return (
        CandidateMatch(student, 0.93),
        CandidateMatch(other, 0.30),
    )


def test_fast_person_switch_requires_fresh_consensus_without_gap() -> None:
    """Siswa B langsung menggantikan A tanpa frame kosong di antaranya.

    track_id kamera tetap sama (seperti LocalRecognizer); bukti A wajib
    dibuang saat Top-1 berbalik dan B wajib membangun konsensus segar
    sebelum diterima. Tidak boleh ada accept tercampur dari dua orang.
    """
    calls: list[str] = []
    face = FaceDetection(
        box=BoundingBox(10, 20, 80, 90),
        confidence=0.99,
        landmarks=((30, 45), (65, 45), (48, 60), (35, 82), (62, 82)),
    )
    script = [
        _matches_for(SWITCH_PERSON_A, SWITCH_PERSON_B),
        _matches_for(SWITCH_PERSON_A, SWITCH_PERSON_B),
        _matches_for(SWITCH_PERSON_A, SWITCH_PERSON_B),
        _matches_for(SWITCH_PERSON_B, SWITCH_PERSON_A),
        _matches_for(SWITCH_PERSON_B, SWITCH_PERSON_A),
        _matches_for(SWITCH_PERSON_B, SWITCH_PERSON_A),
    ]
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face,)),
        quality_assessor=FakeFaceQualityAssessor(
            calls, FaceQuality(score=0.95, acceptable=True)
        ),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(enabled=False, required=False),
        liveness_model=None,
        embedder=FakeFaceEmbedder(
            calls,
            FaceEmbedding((0.6, 0.8), "fake-embedder", "test", True),
        ),
        matcher=_ScriptedMatcher(script),
        temporal_decision=MultiFrameDecisionEngine(
            TemporalDecisionConfig(
                min_top1_similarity=0.8,
                min_top1_top2_margin=0.2,
                minimum_agreeing_frames=3,
                sample_every_n_frames=1,
                best_frame_count=3,
                max_history_frames=5,
            )
        ),
    )
    observations = [
        FrameObservation(
            track_id="camera-fixed",
            captured_at=datetime(2026, 1, 1, tzinfo=UTC)
            + timedelta(milliseconds=100 * i),
        )
        for i in range(6)
    ]
    decisions = [pipeline.process(any_frame(), (), obs) for obs in observations]

    assert [d.state for d in decisions[:3]] == [
        "collecting",
        "collecting",
        "accepted",
    ]
    assert decisions[2].decision is not None
    assert decisions[2].decision.student_id == SWITCH_PERSON_A
    # Tepat setelah berbalik: konsensus segar, belum boleh accept siapa pun.
    assert decisions[3].state == "collecting"
    assert decisions[3].observation_count == 1
    assert decisions[4].state == "collecting"
    # Bukti penuh B -> diterima sebagai B, bukan A yang tercampur.
    assert decisions[5].state == "accepted"
    assert decisions[5].decision is not None
    assert decisions[5].decision.student_id == SWITCH_PERSON_B


def test_overlap_and_disjoint_target_restarts_consensus() -> None:
    calls: list[str] = []
    foreground = FaceDetection(BoundingBox(70, 80, 90, 105), 0.98)
    occluding = FaceDetection(BoundingBox(125, 100, 55, 70), 0.97)
    nearby = FaceDetection(BoundingBox(178, 80, 90, 105), 0.98)
    sequences = [
        (foreground,),
        (foreground,),
        (foreground, occluding),
        (foreground,),
        (foreground,),
        (foreground,),
        (nearby,),
        (nearby,),
        (nearby,),
    ]
    detector = FakeFaceDetector(calls, ())

    class Assessor(FakeFaceQualityAssessor):
        min_face_pixels = 80

    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=detector,
        quality_assessor=Assessor(calls, FaceQuality(score=0.95, acceptable=True)),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(enabled=False, required=False),
        liveness_model=None,
        embedder=FakeFaceEmbedder(
            calls, FaceEmbedding((0.6, 0.8), "fake-embedder", "test", True)
        ),
        matcher=FakeMatcher(calls, _matches_for(SWITCH_PERSON_A, SWITCH_PERSON_B)),
        temporal_decision=MultiFrameDecisionEngine(
            TemporalDecisionConfig(
                min_top1_similarity=0.8,
                min_top1_top2_margin=0.2,
                minimum_agreeing_frames=3,
                sample_every_n_frames=1,
                best_frame_count=3,
                max_history_frames=5,
            )
        ),
    )
    frame = type("Frame", (), {"shape": (480, 640, 3)})()
    decisions = []
    for i, detections in enumerate(sequences):
        calls.clear()
        detector.faces = detections
        result = pipeline.process(
            frame,
            (),
            FrameObservation(
                "camera-fixed",
                datetime(2026, 1, 1, tzinfo=UTC) + timedelta(milliseconds=100 * i),
            ),
        )
        if i == 2:
            assert "embed" not in calls
            assert result.decision.reason_code == "multiple_faces"
        decisions.append(result)

    # The fake matcher deliberately returns the same candidate even after a
    # location change. Geometry must independently prevent carrying evidence.
    assert [decision.state for decision in decisions] == [
        "collecting",
        "collecting",
        "retry_frontal",
        "collecting",
        "collecting",
        "accepted",
        "collecting",
        "collecting",
        "accepted",
    ]
    assert decisions[6].observation_count == 1


def test_pipeline_replay_skips_inference_and_replays_prior_decision() -> None:
    """A retried burst must cost zero inference and change no track state.

    The pipeline asks the temporal engine first: a replayed observation
    (same track id, timestamps at or before the last observed instant) is
    answered from the prior decision without running detection or matching.
    """
    from datetime import timedelta

    from recognition_core.temporal import (
        MultiFrameDecisionEngine,
        TemporalDecisionConfig,
    )

    calls: list[str] = []
    face = FaceDetection(
        box=BoundingBox(10, 20, 80, 90),
        confidence=0.99,
        landmarks=((30, 45), (65, 45), (48, 60), (35, 82), (62, 82)),
    )
    quality = FaceQuality(score=0.95, acceptable=True, signals=(("blur", 0.02),))
    live = LivenessDecision(state="live", live_score=0.98, required=True, passed=True)
    embedding = FaceEmbedding(
        values=(0.6, 0.8),
        model_name="fake-embedder",
        model_version="test",
        normalized=True,
    )
    matches = (
        CandidateMatch(student_id=STUDENT_ID, similarity=0.92),
        CandidateMatch(student_id=UUID(int=78), similarity=0.3),
    )
    engine = MultiFrameDecisionEngine(
        TemporalDecisionConfig(
            min_top1_similarity=0.8,
            min_top1_top2_margin=0.2,
            minimum_agreeing_frames=3,
            sample_every_n_frames=1,
            best_frame_count=3,
            max_history_frames=5,
        )
    )
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face,)),
        quality_assessor=FakeFaceQualityAssessor(calls, quality),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(
            enabled=True,
            required=True,
            min_live_score=0.6,
        ),
        liveness_model=FakeLivenessModel(calls, live),
        embedder=FakeFaceEmbedder(calls, embedding),
        matcher=FakeMatcher(calls, matches),
        temporal_decision=engine,
    )
    gallery = (
        dummy_gallery_entry(STUDENT_ID, embedding),
        dummy_gallery_entry(UUID(int=78), embedding),
    )
    base = datetime(2026, 1, 1, tzinfo=UTC)
    observations = [
        FrameObservation(
            track_id=TEACHER_TRACK,
            captured_at=base + timedelta(milliseconds=100 * frame),
        )
        for frame in (1, 2, 3)
    ]

    decisions = [pipeline.process(any_frame(), gallery, obs) for obs in observations]
    assert [decision.state for decision in decisions] == [
        "collecting",
        "collecting",
        "accepted",
    ]
    detect_calls = calls.count("detect")

    replayed = [pipeline.process(any_frame(), gallery, obs) for obs in observations]
    assert replayed == [decisions[-1]] * len(observations)
    assert calls.count("detect") == detect_calls
    assert calls.count("match") == detect_calls


def test_liveness_uses_explicit_model_input_not_recognition_alignment() -> None:
    calls: list[str] = []
    face = FaceDetection(box=BoundingBox(0, 0, 30, 30), confidence=0.95)
    crop = object()

    class Cropper:
        def align(self, frame: object, detection: FaceDetection) -> object:
            assert detection == face
            calls.append("pad_crop")
            return crop

    class PadModel:
        def evaluate(self, image: object) -> LivenessDecision:
            assert image is crop
            calls.append("pad")
            return LivenessDecision(state="spoof", live_score=0.05)

    decision = TrackDecision(
        track_id=TEACHER_TRACK,
        state="rejected",
        decision=RecognitionDecision(outcome="no_match", reason_code="spoof"),
        observation_count=1,
    )
    pipeline = RecognitionPipeline(
        preprocessor=FakePreprocessor(calls),
        detector=FakeFaceDetector(calls, (face,)),
        quality_assessor=FakeFaceQualityAssessor(
            calls, FaceQuality(score=0.9, acceptable=True)
        ),
        aligner=FakeFaceAligner(calls),
        liveness_config=LivenessConfig(enabled=True, required=True, min_live_score=0.6),
        liveness_model=PadModel(),
        liveness_input=Cropper(),
        embedder=FakeFaceEmbedder(
            calls, FaceEmbedding((1.0,), "fake-embedder", "test", True)
        ),
        matcher=FakeMatcher(calls, ()),
        temporal_decision=FakeTemporalDecisionEngine(calls, decision),
    )
    pipeline.process(
        any_frame(), (), FrameObservation(TEACHER_TRACK, datetime.now(UTC))
    )
    assert calls == [
        "sample",
        "preprocess",
        "detect",
        "quality",
        "align",
        "pad_crop",
        "pad",
        "temporal",
    ]
    assert "embed" not in calls and "match" not in calls
