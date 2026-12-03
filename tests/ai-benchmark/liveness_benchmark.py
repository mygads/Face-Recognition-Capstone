"""Evaluate a consented local anti-spoof dataset without setting a threshold.

Manifest columns: path, subject, label (live/spoof), split (calibration/holdout).
Keep the manifest/images outside Git. Reports contain aggregate counts only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

from recognition_core.onnx_liveness import ONNXRuntimeAntiSpoofMN3
from recognition_core.opencv_models import (
    SFaceModel,
    YuNetFaceDetector,
    read_color_image,
)


@dataclass(frozen=True)
class Sample:
    path: Path
    subject: str
    label: str
    split: str


def load_manifest(path: Path) -> list[Sample]:
    root = path.resolve().parent
    rows: list[Sample] = []
    subjects: dict[str, set[str]] = {"calibration": set(), "holdout": set()}
    hashes: set[str] = set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not {"path", "subject", "label", "split"} <= set(reader.fieldnames or ()):
            raise ValueError("Manifest requires path, subject, label, split.")
        for index, row in enumerate(reader, 2):
            subject = row["subject"].strip()
            label, split = row["label"].strip(), row["split"].strip()
            if not subject or label not in {"live", "spoof"} or split not in subjects:
                raise ValueError(f"Invalid metadata at row {index}.")
            image = (root / row["path"]).resolve()
            if not image.is_file():
                raise ValueError(f"Missing image at row {index}.")
            digest = hashlib.sha256(image.read_bytes()).hexdigest()
            if digest in hashes:
                raise ValueError(f"Repeated image content at row {index}.")
            hashes.add(digest)
            subjects[split].add(subject)
            rows.append(Sample(image, subject, label, split))
    if subjects["calibration"] & subjects["holdout"]:
        raise ValueError("Calibration and holdout must have disjoint subjects.")
    for split in subjects:
        if len(subjects[split]) < 2 or {r.label for r in rows if r.split == split} != {
            "live",
            "spoof",
        }:
            raise ValueError(f"{split} needs multiple subjects and both labels.")
    return rows


def summarize(
    samples: list[tuple[str, bool | None, float | None]], threshold: float
) -> dict[str, int | float | None]:
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("Threshold must be between 0 and 1.")
    live = [r for r in samples if r[0] == "live"]
    spoof = [r for r in samples if r[0] == "spoof"]
    live_scored = [r for r in live if r[1] is not None]
    spoof_scored = [r for r in spoof if r[1] is not None]

    def passed(r: tuple[str, bool | None, float | None]) -> bool:
        return r[1] is True and r[2] is not None and r[2] >= threshold

    false_accepts = sum(passed(r) for r in spoof_scored)
    false_rejects = sum(not passed(r) for r in live_scored)
    live_unscored = len(live) - len(live_scored)
    spoof_unscored = len(spoof) - len(spoof_scored)
    return {
        "threshold": threshold,
        "live_total": len(live),
        "spoof_total": len(spoof),
        "live_unscored": live_unscored,
        "spoof_unscored": spoof_unscored,
        "false_accepts": false_accepts,
        "false_rejects_scored": false_rejects,
        "apcer_scored": false_accepts / len(spoof_scored) if spoof_scored else None,
        "bpcer_scored": false_rejects / len(live_scored) if live_scored else None,
        "end_to_end_live_reject_rate": (false_rejects + live_unscored) / len(live)
        if live
        else None,
        "end_to_end_attack_accept_rate": false_accepts / len(spoof) if spoof else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--split", choices=["calibration", "holdout"], required=True)
    parser.add_argument("--threshold", type=float)
    parser.add_argument("--yunet", required=True, type=Path)
    parser.add_argument("--sface", required=True, type=Path)
    parser.add_argument("--antispoof", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.split == "holdout" and args.threshold is None:
        parser.error(
            "Holdout requires a preselected threshold; no holdout grid search."
        )
    rows = load_manifest(args.manifest)
    detector = YuNetFaceDetector(args.yunet)
    aligner = SFaceModel(args.sface, model_version=args.sface.stem)
    model = ONNXRuntimeAntiSpoofMN3(args.antispoof, model_version=args.antispoof.stem)
    observations: list[tuple[str, bool | None, float | None]] = []
    for row in rows:
        if row.split != args.split:
            continue
        frame = read_color_image(row.path)
        faces = detector.detect(frame)
        if len(faces) != 1:
            observations.append((row.label, None, None))
            continue
        result = model.evaluate(aligner.align(frame, faces[0]))
        observations.append((row.label, result.state == "live", result.live_score))
    grid = (
        [args.threshold]
        if args.threshold is not None
        else [i / 100 for i in range(101)]
    )
    report = {
        "scope": (
            "Single-frame aligned-face liveness; no attendance decisions; "
            "evaluate burst and quality gates separately."
        ),
        "split": args.split,
        "subjects": len({row.subject for row in rows if row.split == args.split}),
        "model_hashes": {
            name: hashlib.sha256(path.read_bytes()).hexdigest()
            for name, path in (
                ("yunet", args.yunet),
                ("sface", args.sface),
                ("antispoof", args.antispoof),
            )
        },
        "manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
        "results": [summarize(observations, threshold) for threshold in grid],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"Evaluated {len(observations)} local {args.split} samples. "
        "No threshold activated."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
