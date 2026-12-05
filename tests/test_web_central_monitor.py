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
                "window": 256,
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
                "unexpected_private_field": "not telemetry",
            },
        }
    )
    assert result["busy_pct"] == 20
    assert result["error_pct"] == 10
    assert result["admission"]["waiting"] == 2
    assert result["stages"] == {"total": {"samples": 8, "p50_ms": 10.0, "p95_ms": 20.0}}
    assert "unexpected_private_field" not in result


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
