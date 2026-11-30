"""Offline 1:N evaluation. Never writes thresholds, biometrics or attendance."""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib
import json
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, cast
from uuid import UUID

from ai_benchmark import EmbeddingFunction, OpenCVEmbeddingRunner

from recognition_core.domain import FaceEmbedding, GalleryEntry
from recognition_core.matching import CosineSimilarityMatcher

Role = Literal["gallery", "genuine", "unknown"]
CONDITIONS = frozenset(
    {
        "normal",
        "low_light",
        "backlight",
        "distance",
        "pose",
        "occlusion",
        "multiple_faces",
        "other",
    }
)


class RosterInputError(ValueError):
    """Validation errors safe to display without exposing file or identity data."""


@dataclass(frozen=True, slots=True)
class Sample:
    path: Path
    person: str
    condition: str
    role: Role


@dataclass(slots=True)
class Counts:
    genuine_attempts: int = 0
    unknown_attempts: int = 0
    genuine_extraction_failures: int = 0
    unknown_extraction_failures: int = 0
    genuine_correct: int = 0
    genuine_wrong_identity: int = 0
    genuine_rejected: int = 0
    unknown_accepted: int = 0
    unknown_rejected: int = 0

    def summary(self) -> dict[str, int | float | None]:
        def rate(count: int, total: int) -> float | None:
            return count / total if total else None

        genuine_scored = self.genuine_attempts - self.genuine_extraction_failures
        unknown_scored = self.unknown_attempts - self.unknown_extraction_failures
        missed = self.genuine_wrong_identity + self.genuine_rejected
        return {
            **asdict(self),
            "genuine_scored": genuine_scored,
            "unknown_scored": unknown_scored,
            "fnir_scored": rate(missed, genuine_scored),
            "fpir_scored": rate(self.unknown_accepted, unknown_scored),
            "fnir_all_attempts": rate(
                missed + self.genuine_extraction_failures, self.genuine_attempts
            ),
            "fpir_all_attempts": rate(self.unknown_accepted, self.unknown_attempts),
        }


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def load_roster_manifest(path: Path) -> list[Sample]:
    samples: list[Sample] = []
    seen: set[str] = set()
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        fields = {"path", "person_id", "condition", "role"}
        if not fields.issubset(reader.fieldnames or ()):
            raise RosterInputError("CSV requires path, person_id, condition, role")
        for index, row in enumerate(reader, start=2):
            values = [
                (row.get(name) or "").strip()
                for name in ("path", "person_id", "condition", "role")
            ]
            filename, person, condition, role = values
            if (
                not filename
                or not person
                or condition not in CONDITIONS
                or role not in ("gallery", "genuine", "unknown")
            ):
                raise RosterInputError(f"Manifest row {index} has invalid fields")
            try:
                image = (path.parent / filename).resolve(strict=True)
                if not image.is_file():
                    raise RosterInputError("Not a regular image file")
                digest = _sha256(image)
            except (OSError, ValueError) as exc:
                raise RosterInputError(f"Manifest row {index} cannot be read") from exc
            if digest in seen:
                raise RosterInputError(
                    f"Manifest row {index} repeats exact image bytes"
                )
            seen.add(digest)
            samples.append(Sample(image, person, condition, cast(Role, role)))
    validate_roster(samples)
    return samples


def validate_roster(samples: Sequence[Sample]) -> list[str]:
    gallery = {sample.person for sample in samples if sample.role == "gallery"}
    genuine = {sample.person for sample in samples if sample.role == "genuine"}
    unknown = {sample.person for sample in samples if sample.role == "unknown"}
    if len(gallery) < 2 or not genuine or not unknown:
        raise RosterInputError(
            "Need at least two gallery identities and both probe groups"
        )
    if genuine - gallery or unknown & gallery:
        raise RosterInputError(
            "Genuine probes must be in roster; unknown probes must not"
        )
    if gallery - genuine:
        raise RosterInputError("Each gallery identity needs a held-out genuine probe")
    return sorted(gallery)


def _decide(
    embedding: FaceEmbedding,
    gallery: Sequence[GalleryEntry],
    matcher: CosineSimilarityMatcher,
    threshold: float,
    margin: float,
) -> UUID | None:
    # Production ranks by maximum template score per distinct person.
    ranked = matcher.match(embedding, gallery, limit=len(gallery))
    if not ranked:
        return None
    top1 = ranked[0]
    top2 = next((row for row in ranked if row.student_id != top1.student_id), None)
    if top2 is None or top1.similarity < threshold:
        return None
    return top1.student_id if top1.similarity - top2.similarity >= margin else None


def _count(
    counts: Counts,
    role: Role,
    expected: UUID | None,
    decision: UUID | None,
    extraction_failed: bool,
) -> None:
    if role == "genuine":
        counts.genuine_attempts += 1
        if extraction_failed:
            counts.genuine_extraction_failures += 1
        elif decision is None:
            counts.genuine_rejected += 1
        elif decision == expected:
            counts.genuine_correct += 1
        else:
            counts.genuine_wrong_identity += 1
    elif role == "unknown":
        counts.unknown_attempts += 1
        if extraction_failed:
            counts.unknown_extraction_failures += 1
        elif decision is None:
            counts.unknown_rejected += 1
        else:
            counts.unknown_accepted += 1


def _latency(samples: Sequence[float]) -> dict[str, int | float | None]:
    ordered = sorted(samples)
    return {
        "count": len(ordered),
        "p95_ms": (
            round(ordered[math.ceil(0.95 * len(ordered)) - 1], 3) if ordered else None
        ),
    }


def evaluate_roster(
    samples: Sequence[Sample],
    embed: EmbeddingFunction,
    *,
    threshold: float,
    margin: float,
    max_comparisons: int = 1_000_000,
) -> dict[str, object]:
    if not math.isfinite(threshold) or not -1 <= threshold <= 1:
        raise RosterInputError("Top1 threshold must be finite in [-1, 1]")
    if not math.isfinite(margin) or not 0 < margin <= 2:
        raise RosterInputError("Distinct-identity margin must be finite in (0, 2]")
    labels = validate_roster(samples)
    targets = [x for x in samples if x.role == "gallery"]
    probes = [x for x in samples if x.role != "gallery"]
    if max_comparisons < 1 or len(targets) * len(probes) > max_comparisons:
        raise RosterInputError(
            "Evaluation exceeds the configured template-comparison limit"
        )
    ids = {label: UUID(int=index) for index, label in enumerate(labels, start=1)}
    gallery: list[GalleryEntry] = []
    for index, sample in enumerate(targets, start=1):
        try:
            vector, _ = embed(sample.path)
            gallery.append(GalleryEntry(ids[sample.person], vector))
        except ValueError as exc:
            raise RosterInputError(
                f"Gallery sample {index} could not be embedded; roster not shrunk"
            ) from exc
    matcher = CosineSimilarityMatcher()
    overall = Counts()
    per_condition: dict[str, Counts] = {}
    match_ms: list[float] = []
    total_ms: list[float] = []
    for sample in probes:
        started = time.perf_counter()
        decision = None
        failed = False
        try:
            probe, _ = embed(sample.path)
        except ValueError:
            failed = True
        else:
            match_start = time.perf_counter()
            decision = _decide(probe, gallery, matcher, threshold, margin)
            match_ms.append((time.perf_counter() - match_start) * 1000)
        total_ms.append((time.perf_counter() - started) * 1000)
        condition_counts = per_condition.setdefault(sample.condition, Counts())
        for counts in (overall, condition_counts):
            _count(counts, sample.role, ids.get(sample.person), decision, failed)
    return {
        "scope": "offline_single_image_roster_search_not_attendance",
        "gallery_identities": len(labels),
        "gallery_templates": len(gallery),
        "top1_threshold": threshold,
        "raw_distinct_identity_margin": margin,
        "metrics": overall.summary(),
        "by_condition": {k: v.summary() for k, v in sorted(per_condition.items())},
        "matching_latency": _latency(match_ms),
        "file_to_decision_latency": _latency(total_ms),
        "production_threshold_selected": False,
    }


def write_report(report: Mapping[str, object]) -> None:
    print(json.dumps(report, indent=2, allow_nan=False))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--yunet-model", required=True, type=Path)
    parser.add_argument("--sface-model", required=True, type=Path)
    parser.add_argument("--top1-threshold", required=True, type=float)
    parser.add_argument("--margin", required=True, type=float)
    parser.add_argument("--detector-score-threshold", type=float, default=0.9)
    args = parser.parse_args(argv)
    try:
        samples = load_roster_manifest(args.manifest)
        detector = OpenCVEmbeddingRunner(
            args.yunet_model,
            args.sface_model,
            score_threshold=args.detector_score_threshold,
        )
        report = evaluate_roster(
            samples, detector, threshold=args.top1_threshold, margin=args.margin
        )
        report["provenance"] = {
            "manifest_sha256": _sha256(args.manifest),
            "yunet_sha256": _sha256(args.yunet_model),
            "sface_sha256": _sha256(args.sface_model),
            "detector_score_threshold": args.detector_score_threshold,
            "opencv_version": str(importlib.import_module("cv2").__version__),
        }
        write_report(report)
    except (OSError, RuntimeError, ValueError) as exc:
        # Do not echo potentially sensitive dataset paths from system errors.
        if isinstance(exc, RosterInputError):
            parser.exit(2, f"roster benchmark: {exc}\n")
        parser.exit(2, "roster benchmark: could not load local input or model\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
