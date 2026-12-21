from __future__ import annotations

import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Callable, Final, TypeVar

from recognition_core.domain import (
    CandidateMatch,
    FaceDetection,
    FaceQuality,
    FrameObservation,
    GalleryEntry,
    LivenessDecision,
    RecognitionDecision,
    TrackDecision,
)
from recognition_core.face_selection import FaceTargetTracker, select_primary_face
from recognition_core.liveness import (
    LivenessConfig,
    apply_liveness_policy,
    liveness_not_evaluated,
)
from recognition_core.protocols import (
    FaceAligner,
    FaceDetector,
    FaceEmbedder,
    FaceQualityAssessor,
    ImageFrame,
    LivenessModel,
    Matcher,
    Preprocessor,
    TemporalDecisionEngine,
)

_NO_DETECTION: Final = "no_face"
_MULTIPLE_DETECTIONS: Final = "multiple_faces"
_QUALITY_REJECTED: Final = "quality_rejected"
_LIVENESS_REJECTED: Final = "liveness_rejected"
_Result = TypeVar("_Result")


def _timed_stage(
    observer: Callable[[str, float], None] | None,
    stage: str,
    operation: Callable[[], _Result],
) -> _Result:
    if observer is None:
        return operation()
    started = time.perf_counter_ns()
    try:
        return operation()
    finally:
        observer(stage, (time.perf_counter_ns() - started) / 1_000_000)


@dataclass(slots=True)
class RecognitionPipeline:
    preprocessor: Preprocessor
    detector: FaceDetector
    quality_assessor: FaceQualityAssessor
    aligner: FaceAligner
    liveness_config: LivenessConfig
    liveness_model: LivenessModel | None
    embedder: FaceEmbedder
    matcher: Matcher
    temporal_decision: TemporalDecisionEngine
    max_candidates: int = 2
    foreground_dominance_ratio: float = 1.8
    target_tracker: FaceTargetTracker = field(default_factory=FaceTargetTracker)
    require_single_face: bool = False
    # PAD models may require detector crops rather than recognition alignment.
    liveness_input: FaceAligner | None = None

    def __post_init__(self) -> None:
        if self.max_candidates < 1:
            raise ValueError("max_candidates must be positive.")
        if (
            not math.isfinite(self.foreground_dominance_ratio)
            or self.foreground_dominance_ratio <= 1
        ):
            raise ValueError("foreground_dominance_ratio must be greater than 1.")
        if self.liveness_config.enabled and self.liveness_model is None:
            raise ValueError("Enabled liveness requires a configured model.")

    def process(
        self,
        frame: ImageFrame,
        gallery: Sequence[GalleryEntry],
        observation: FrameObservation,
        *,
        timing_observer: Callable[[str, float], None] | None = None,
        target_observer: Callable[[FaceDetection, bool, CandidateMatch | None], None]
        | None = None,
    ) -> TrackDecision:
        if not _timed_stage(
            timing_observer,
            "temporal_sampling",
            lambda: self.temporal_decision.should_sample(observation),
        ):
            return _timed_stage(
                timing_observer,
                "temporal_decision",
                lambda: self.temporal_decision.on_skipped(observation),
            )

        processed = _timed_stage(
            timing_observer,
            "preprocess",
            lambda: self.preprocessor.preprocess(frame),
        )
        detections = _timed_stage(
            timing_observer,
            "detect",
            lambda: self.detector.detect(processed),
        )
        matches: tuple[CandidateMatch, ...] = ()

        selection = _timed_stage(
            timing_observer,
            "face_selection",
            lambda: select_primary_face(
                tuple(detections),
                min_face_pixels=float(
                    getattr(self.quality_assessor, "min_face_pixels", 0.0)
                ),
                dominance_ratio=self.foreground_dominance_ratio,
            ),
        )

        if selection.selected_index is None or (
            self.require_single_face and len(detections) != 1
        ):
            self.target_tracker.clear(observation.track_id)
            code = _NO_DETECTION if not detections else _MULTIPLE_DETECTIONS
            quality = FaceQuality(
                score=0.0,
                acceptable=False,
                reason_codes=(code,),
            )
            liveness = liveness_not_evaluated(self.liveness_config, reason_code=code)
        else:
            detection = detections[selection.selected_index]
            frame_shape = getattr(processed, "shape", None)
            frame_height = int(frame_shape[0]) if frame_shape is not None else 0
            frame_width = int(frame_shape[1]) if frame_shape is not None else 0
            target_switched = self.target_tracker.update(
                observation.track_id,
                detection,
                frame_width=frame_width,
                frame_height=frame_height,
            )
            if target_switched:
                self.temporal_decision.reset_track(observation.track_id)
            quality = _timed_stage(
                timing_observer,
                "quality",
                lambda: self.quality_assessor.assess(processed, detection),
            )
            if not quality.acceptable:
                quality = FaceQuality(
                    score=quality.score,
                    acceptable=False,
                    signals=quality.signals,
                    reason_codes=quality.reason_codes or (_QUALITY_REJECTED,),
                )
                liveness = liveness_not_evaluated(
                    self.liveness_config,
                    reason_code=_QUALITY_REJECTED,
                )
            else:
                aligned = _timed_stage(
                    timing_observer,
                    "align",
                    lambda: self.aligner.align(processed, detection),
                )
                if self.liveness_config.enabled:
                    assert self.liveness_model is not None
                    liveness_model = self.liveness_model
                    liveness_input = self.liveness_input
                    model_result = _timed_stage(
                        timing_observer,
                        "liveness",
                        lambda: liveness_model.evaluate(
                            liveness_input.align(processed, detection)
                            if liveness_input is not None
                            else aligned
                        ),
                    )
                    liveness = apply_liveness_policy(
                        model_result,
                        self.liveness_config,
                    )
                else:
                    liveness = _timed_stage(
                        timing_observer,
                        "liveness",
                        lambda: apply_liveness_policy(
                            LivenessDecision(state="inconclusive"),
                            self.liveness_config,
                        ),
                    )

                if not liveness.required or liveness.passed is True:
                    probe = _timed_stage(
                        timing_observer,
                        "embed",
                        lambda: self.embedder.embed(aligned),
                    )
                    matches = _timed_stage(
                        timing_observer,
                        "match",
                        lambda: tuple(
                            self.matcher.match(
                                probe,
                                gallery,
                                limit=self.max_candidates,
                            )
                        ),
                    )
                    # The temporal engine needs two DISTINCT identities to
                    # compute a meaningful Top-1/Top-2 margin. A tight matcher
                    # limit can truncate the runner-up when one student owns
                    # several gallery templates, which would otherwise force
                    # every such frame into a fail-closed retry. Re-query once
                    # with a wider limit so the runner-up survives; the
                    # temporal engine stays authoritative for the
                    # accept/retry decision on the wider candidate set.
                    if (
                        len(gallery) > len(matches)
                        and len({match.student_id for match in matches}) < 2
                    ):
                        matches = _timed_stage(
                            timing_observer,
                            "match",
                            lambda: tuple(
                                self.matcher.match(
                                    probe,
                                    gallery,
                                    limit=len(gallery),
                                )
                            ),
                        )
                elif liveness.reason_code is None:
                    liveness = LivenessDecision(
                        state=liveness.state,
                        live_score=liveness.live_score,
                        reason_code=_LIVENESS_REJECTED,
                        required=liveness.required,
                        passed=liveness.passed,
                    )

            if target_observer is not None:
                target_observer(
                    detection, target_switched, matches[0] if matches else None
                )

        decision = _timed_stage(
            timing_observer,
            "temporal_decision",
            lambda: self.temporal_decision.decide(
                observation,
                matches,
                quality,
                liveness,
            ),
        )
        if liveness.required and liveness.passed is not True:
            return self._prevent_required_liveness_bypass(decision, liveness)
        return decision

    @staticmethod
    def _prevent_required_liveness_bypass(
        decision: TrackDecision,
        liveness: LivenessDecision,
    ) -> TrackDecision:
        """Fail closed if a custom temporal engine returns accept on failed PAD."""
        if decision.state != "accepted":
            return decision
        if liveness.state == "spoof":
            return TrackDecision(
                track_id=decision.track_id,
                state="rejected",
                decision=RecognitionDecision(
                    outcome="no_match",
                    liveness_score=liveness.live_score,
                    reason_code=liveness.reason_code or _LIVENESS_REJECTED,
                ),
                observation_count=decision.observation_count,
            )
        return TrackDecision(
            track_id=decision.track_id,
            state="retry_frontal",
            decision=RecognitionDecision(
                outcome="retry",
                liveness_score=liveness.live_score,
                reason_code=liveness.reason_code or "liveness_inconclusive",
            ),
            observation_count=decision.observation_count,
            needs_frontal_look=True,
        )
