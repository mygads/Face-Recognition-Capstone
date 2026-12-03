from pathlib import Path

import pytest
from liveness_benchmark import load_manifest, summarize


def test_aggregate_metrics_keep_unscored_visible() -> None:
    report = summarize(
        [
            ("live", True, 0.9),
            ("live", False, 0.2),
            ("live", None, None),
            ("spoof", True, 0.8),
            ("spoof", False, 0.1),
            ("spoof", None, None),
        ],
        0.7,
    )
    assert report["apcer_scored"] == 0.5
    assert report["bpcer_scored"] == 0.5
    assert report["end_to_end_live_reject_rate"] == pytest.approx(2 / 3)
    assert report["end_to_end_attack_accept_rate"] == pytest.approx(1 / 3)
    assert report["live_unscored"] == report["spoof_unscored"] == 1


def test_manifest_rejects_subject_overlap_and_duplicate_content(tmp_path: Path) -> None:
    for n in range(4):
        (tmp_path / f"{n}.jpg").write_bytes(bytes([n]))
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "path,subject,label,split\n0.jpg,a,live,calibration\n1.jpg,b,spoof,calibration\n2.jpg,a,live,holdout\n3.jpg,d,spoof,holdout\n"
    )
    with pytest.raises(ValueError, match="disjoint"):
        load_manifest(manifest)
    manifest.write_text(manifest.read_text().replace("2.jpg,a,", "2.jpg,c,"))
    assert len(load_manifest(manifest)) == 4
    (tmp_path / "2.jpg").write_bytes(bytes([0]))
    with pytest.raises(ValueError, match="Repeated image"):
        load_manifest(manifest)
