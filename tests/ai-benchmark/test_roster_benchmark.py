from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from roster_benchmark import (
    Sample,
    evaluate_roster,
    load_roster_manifest,
    main,
)

from recognition_core.domain import FaceEmbedding


def vector(a: float, b: float) -> FaceEmbedding:
    return FaceEmbedding(
        values=(a, b), model_name="synthetic", model_version="1", normalized=False
    )


@pytest.fixture
def data() -> tuple[list[Sample], dict[str, FaceEmbedding]]:
    gallery = [
        Sample(Path("gallery-a"), "example-alfa", "normal", "gallery"),
        Sample(Path("gallery-a-second"), "example-alfa", "normal", "gallery"),
        Sample(Path("gallery-b"), "example-beta", "normal", "gallery"),
    ]
    probes = [
        Sample(Path("correct-a"), "example-alfa", "normal", "genuine"),
        Sample(Path("wrong-a"), "example-alfa", "pose", "genuine"),
        Sample(Path("tie-b"), "example-beta", "pose", "genuine"),
        Sample(Path("unreadable-b"), "example-beta", "low_light", "genuine"),
        Sample(Path("false-accept"), "example-gamma", "normal", "unknown"),
        Sample(Path("reject"), "example-delta", "pose", "unknown"),
        Sample(Path("unreadable-unknown"), "example-gamma", "low_light", "unknown"),
    ]
    vectors = {
        "gallery-a": vector(1, 0),
        "gallery-a-second": vector(0.99, 0.01),
        "gallery-b": vector(0, 1),
        "correct-a": vector(1, 0),
        "wrong-a": vector(0, 1),
        "tie-b": vector(1, 1),
        "false-accept": vector(1, 0),
        "reject": vector(-1, -1),
    }
    return gallery + probes, vectors


def test_probes_count_wrong_id_and_extraction_without_leaking_labels(
    data: tuple[list[Sample], dict[str, FaceEmbedding]],
) -> None:
    rows, vectors = data

    def runner(path: Path) -> tuple[FaceEmbedding, Mapping[str, float]]:
        if path.name not in vectors:
            raise ValueError("Failure containing private metadata")
        return vectors[path.name], {}

    report = evaluate_roster(rows, runner, threshold=0.70, margin=0.12)
    assert report["gallery_identities"] == 2
    assert report["gallery_templates"] == 3
    metrics = report["metrics"]
    assert isinstance(metrics, dict)
    assert metrics["genuine_attempts"] == 4
    assert metrics["genuine_correct"] == 1
    assert metrics["genuine_wrong_identity"] == 1
    assert metrics["genuine_rejected"] == 1
    assert metrics["genuine_extraction_failures"] == 1
    assert metrics["fnir_scored"] == pytest.approx(2 / 3)
    assert metrics["fnir_all_attempts"] == pytest.approx(3 / 4)
    assert metrics["unknown_attempts"] == 3
    assert metrics["unknown_accepted"] == 1
    assert metrics["unknown_extraction_failures"] == 1
    assert metrics["fpir_scored"] == pytest.approx(1 / 2)
    assert metrics["fpir_all_attempts"] == pytest.approx(1 / 3)
    conditions = report["by_condition"]
    assert isinstance(conditions, dict)
    assert conditions["low_light"]["fpir_scored"] is None
    assert conditions["low_light"]["fnir_scored"] is None
    assert report["production_threshold_selected"] is False
    output = json.dumps(report)
    assert "example-" not in output
    assert "unreadable" not in output
    assert "private metadata" not in output


@pytest.mark.parametrize("margin", [0, -1, 2.1, float("nan")])
def test_margin_must_exclude_ties(
    data: tuple[list[Sample], dict[str, FaceEmbedding]], margin: float
) -> None:
    rows, _ = data
    with pytest.raises(ValueError, match="margin"):
        evaluate_roster(
            rows, lambda _: (vector(1, 0), {}), threshold=0.7, margin=margin
        )


def test_guard_single_identity_wrong_labels_and_budget(
    data: tuple[list[Sample], dict[str, FaceEmbedding]],
) -> None:
    rows, _ = data

    def unused(_: Path) -> tuple[FaceEmbedding, Mapping[str, float]]:
        pytest.fail("validation must precede feature extraction")

    with pytest.raises(ValueError, match="two gallery"):
        evaluate_roster(rows[:2] + rows[3:], unused, threshold=0.7, margin=0.1)
    rows[-1] = Sample(Path("unknown-a"), "example-alfa", "normal", "unknown")
    with pytest.raises(ValueError, match="unknown probes"):
        evaluate_roster(rows, unused, threshold=0.7, margin=0.1)
    with pytest.raises(ValueError, match="comparison"):
        evaluate_roster(rows[:-1], unused, threshold=0.7, margin=0.1, max_comparisons=1)


def test_gallery_failure_cannot_silently_remove_person(
    data: tuple[list[Sample], dict[str, FaceEmbedding]],
) -> None:
    rows, _ = data

    def failed(_: Path) -> tuple[FaceEmbedding, Mapping[str, float]]:
        raise ValueError("local path")

    with pytest.raises(ValueError, match="roster not shrunk"):
        evaluate_roster(rows, failed, threshold=0.7, margin=0.1)


def test_cross_split_exact_duplicate_bytes_are_refused(tmp_path: Path) -> None:
    (tmp_path / "gallery.jpg").write_bytes(b"synthetic fixture")
    (tmp_path / "probe.jpg").write_bytes(b"synthetic fixture")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "path,person_id,condition,role\n"
        "gallery.jpg,person-a,normal,gallery\n"
        "probe.jpg,person-a,normal,genuine\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="repeats exact image bytes"):
        load_roster_manifest(manifest)


def test_cli_failure_does_not_echo_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit, match="2"):
        main(
            [
                "--manifest",
                str(tmp_path / "private-manifest.csv"),
                "--yunet-model",
                "unused",
                "--sface-model",
                "unused",
                "--top1-threshold",
                "0.7",
                "--margin",
                "0.1",
            ]
        )
    stderr = capsys.readouterr().err
    assert "could not load local input or model" in stderr
    assert "private-manifest" not in stderr


def test_cli_outputs_aggregate_metrics_and_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [
        ("gallery-a.jpg", "private-a", "gallery"),
        ("gallery-b.jpg", "private-b", "gallery"),
        ("probe-a.jpg", "private-a", "genuine"),
        ("probe-b.jpg", "private-b", "genuine"),
        ("probe-u.jpg", "private-unknown", "unknown"),
    ]
    manifest = tmp_path / "holdout.csv"
    manifest.write_text(
        "path,person_id,condition,role\n"
        + "".join(f"{path},{label},normal,{role}\n" for path, label, role in rows),
        encoding="utf-8",
    )
    for name, _, _ in rows:
        (tmp_path / name).write_bytes(name.encode())
    yunet = tmp_path / "yu.onnx"
    sface = tmp_path / "sf.onnx"
    yunet.write_bytes(b"Synthetic detector file")
    sface.write_bytes(b"Synthetic recognition file")

    class SyntheticRunner:
        def __init__(
            self, _yunet: Path, _sface: Path, *, score_threshold: float
        ) -> None:
            assert score_threshold == 0.9

        def __call__(self, path: Path) -> tuple[FaceEmbedding, Mapping[str, float]]:
            if path.stem.endswith("-a"):
                return vector(1, 0), {}
            if path.stem.endswith("-b"):
                return vector(0, 1), {}
            return vector(-1, -1), {}

    monkeypatch.setattr("roster_benchmark.OpenCVEmbeddingRunner", SyntheticRunner)
    assert (
        main(
            [
                "--manifest",
                str(manifest),
                "--yunet-model",
                str(yunet),
                "--sface-model",
                str(sface),
                "--top1-threshold",
                "0.7",
                "--margin",
                "0.1",
            ]
        )
        == 0
    )
    result = capsys.readouterr()
    report = json.loads(result.out)
    assert report["metrics"]["genuine_correct"] == 2
    assert report["metrics"]["unknown_rejected"] == 1
    assert len(report["provenance"]["manifest_sha256"]) == 64
    assert "private-" not in result.out
    assert not result.err
