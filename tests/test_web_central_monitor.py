"""Monitor reports only aggregate telemetry and does not invent missing data."""

from __future__ import annotations

import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_monitor_unavailable_is_not_zero_error_rate() -> None:
    module = runpy.run_path(str(ROOT / "scripts" / "monitor-web-central.py"))
    summarize = module["summarize_metrics"]
    assert summarize({"status": "unavailable", "http_status": 503}) == {
        "status": "unavailable",
        "http_status": 503,
    }


def test_monitor_aggregates_without_unexpected_fields() -> None:
    module = runpy.run_path(str(ROOT / "scripts" / "monitor-web-central.py"))
    summarize = module["summarize_metrics"]
    result = summarize(
        {
            "status": "ready",
            "metrics": {
                "counts": {"processed": 7, "busy": 2, "error": 1},
                "error_counts": {
                    "gallery_missing": 1,
                    "model_version_mismatch": 0,
                    "invalid_burst": 0,
                    "inference_timeout": 0,
                    "other": 0,
                    "unexpected_private_field": 9,
                },
                "window": 256,
                "quality_counts": {
                    "no_face": 1,
                    "multiple_faces": 0,
                    "face_too_small": 0,
                    "frame_blurry": 0,
                    "lighting_out_of_range": 0,
                    "other": 0,
                    "unexpected_private_field": 1,
                },
                "stages": {
                    "total": {"samples": 8, "p50_ms": 10, "p95_ms": 20},
                    "unexpected": {"samples": 99},
                },
                "admission": {
                    "workers": 2,
                    "workers_busy": 1,
                    "waiting": 2,
                    "max_waiting": 6,
                    "wait_limit_ms": 250,
                },
                "rejection_counts": {
                    "capture_quality": 1,
                    "liveness": 2,
                    "matching": 1,
                    "consensus": 0,
                    "other": 0,
                    "unexpected": 9,
                },
                "unexpected_private_field": "not telemetry",
            },
        }
    )
    assert result["busy_pct"] == 20
    assert result["error_pct"] == 10
    assert result["quality_counts"]["no_face"] == 1
    assert "unexpected_private_field" not in result["quality_counts"]
    assert result["admission"]["waiting"] == 2
    assert result["stages"] == {"total": {"samples": 8, "p50_ms": 10.0, "p95_ms": 20.0}}
    assert "unexpected_private_field" not in result
    assert result["error_counts"]["gallery_missing"] == 1
    assert "unexpected_private_field" not in result["error_counts"]
    assert result["rejection_counts"] == {
        "capture_quality": 1,
        "liveness": 2,
        "matching": 1,
        "consensus": 0,
        "other": 0,
    }


def test_monitor_no_samples_does_not_report_rate() -> None:
    module = runpy.run_path(str(ROOT / "scripts" / "monitor-web-central.py"))
    result = module["summarize_metrics"](
        {
            "status": "ready",
            "metrics": {
                "counts": {"processed": 0, "busy": 0, "error": 0},
                "window": 256,
                "stages": {},
            },
        }
    )
    assert result["busy_pct"] is None
    assert result["error_pct"] is None
    assert result["admission"] is None
    assert result["rejection_counts"] is None
    assert result["error_counts"] is None
    assert result["quality_counts"] is None


def test_guarded_pilot_does_not_invent_an_inference_failure() -> None:
    module = runpy.run_path(str(ROOT / "scripts" / "monitor-web-central.py"))
    assess = module["assess"]
    report = {
        "capture_approved": False,
        "containers": [
            {
                "service": "api",
                "health": "healthy",
                "oom_killed": False,
                "memory_percent": "10.00%",
            }
        ],
        "inference": {"status": "unavailable", "http_status": 503},
    }
    assert assess(report) == []
    report["capture_approved"] = True
    assert assess(report) == [
        {"service": "ai-service", "code": "inference_unavailable"}
    ]


def test_monitor_alerts_for_oom_and_memory_pressure() -> None:
    module = runpy.run_path(str(ROOT / "scripts" / "monitor-web-central.py"))
    assert module["assess"](
        {
            "capture_approved": False,
            "containers": [
                {
                    "service": "db",
                    "health": "healthy",
                    "oom_killed": True,
                    "memory_percent": "85.01%",
                }
            ],
            "inference": {"status": "unavailable"},
        }
    ) == [
        {"service": "db", "code": "container_unhealthy"},
        {"service": "db", "code": "memory_high"},
    ]
