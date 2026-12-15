"""Read-only snapshot for a Web Central Compose pilot; never publish it."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import UTC, datetime
from typing import Any

# Run inside the AI container, where the service credential already exists.
# The request is confined to loopback and redirects/proxies are disabled.
METRICS_PROBE = """
import json
import os
import urllib.error
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

try:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect()
    )
    request = urllib.request.Request(
        "http://127.0.0.1:8001/internal/web-capture/metrics",
        headers={"Authorization": "Bearer " + os.environ[
            "PRESENSI_WEB_CAPTURE_SHARED_SECRET"
        ]},
    )
    with opener.open(request, timeout=5) as response:
        payload = json.loads(response.read(65536))
    print(json.dumps({"status": "ready", "metrics": payload}))
except urllib.error.HTTPError as exc:
    print(json.dumps({"status": "unavailable", "http_status": exc.code}))
except (OSError, ValueError, KeyError):
    print(json.dumps({"status": "unavailable"}))
"""


def docker(*args: str) -> str:
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=20, check=True
    )
    return result.stdout


def summarize_metrics(report: dict[str, Any]) -> dict[str, Any]:
    if report.get("status") != "ready":
        code = report.get("http_status")
        return {
            "status": "unavailable",
            "http_status": code if isinstance(code, int) else None,
        }
    metrics = report["metrics"]
    counts = {
        key: int(metrics["counts"][key]) for key in ("processed", "busy", "error")
    }
    if any(value < 0 for value in counts.values()):
        raise ValueError("Negative counter")
    total = sum(counts.values())
    stages = {}
    for key in (
        "queue_wait",
        "unpack",
        "gallery",
        "decode",
        "detect",
        "liveness",
        "embed",
        "match",
        "inference",
        "total",
    ):
        if key in metrics["stages"]:
            stage = metrics["stages"][key]
            stages[key] = {
                "samples": int(stage["samples"]),
                "p50_ms": float(stage["p50_ms"]),
                "p95_ms": float(stage["p95_ms"]),
            }
    admission = metrics.get("admission")
    quality = metrics.get("quality_counts")
    quality_summary = None
    if isinstance(quality, dict):
        quality_summary = {
            key: int(quality[key])
            for key in (
                "no_face",
                "multiple_faces",
                "face_too_small",
                "frame_blurry",
                "lighting_out_of_range",
                "other",
            )
        }
        if any(value < 0 for value in quality_summary.values()):
            raise ValueError("Negative quality counter")
    errors = metrics.get("error_counts")
    error_summary = None
    if isinstance(errors, dict):
        error_summary = {
            key: int(errors[key])
            for key in (
                "gallery_missing",
                "model_version_mismatch",
                "invalid_burst",
                "inference_timeout",
                "other",
            )
        }
        if any(value < 0 for value in error_summary.values()):
            raise ValueError("Negative error counter")
    rejection_counts = metrics.get("rejection_counts")
    rejection_summary = (
        {
            key: int(rejection_counts[key])
            for key in ("capture_quality", "liveness", "matching", "consensus", "other")
        }
        if isinstance(rejection_counts, dict)
        else None
    )
    if rejection_summary and any(value < 0 for value in rejection_summary.values()):
        raise ValueError("Negative rejection counter")
    return {
        "status": "ready",
        "counts": counts,
        "error_counts": error_summary,
        "quality_counts": quality_summary,
        "rejection_counts": rejection_summary,
        "busy_pct": round(100 * counts["busy"] / total, 2) if total else None,
        "error_pct": round(100 * counts["error"] / total, 2) if total else None,
        "sample_window": int(metrics["window"]),
        "stages": stages,
        "admission": (
            {
                key: int(admission[key])
                for key in (
                    "workers",
                    "workers_busy",
                    "waiting",
                    "max_waiting",
                    "wait_limit_ms",
                )
            }
            if isinstance(admission, dict)
            else None
        ),
    }


def snapshot(project: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", project):
        raise ValueError("Invalid Compose project name")
    names = [f"{project}-{name}-1" for name in ("db", "api", "ai-service", "web")]
    stats = [
        json.loads(line)
        for line in docker(
            "stats", "--no-stream", "--format", "{{json .}}", *names
        ).splitlines()
        if line.strip()
    ]
    if {item["Name"] for item in stats} != set(names):
        raise ValueError("Unexpected Docker stats scope")
    containers = []
    for item in stats:
        name = item["Name"]
        state = (
            docker(
                "inspect",
                "--format",
                "{{.State.Health.Status}}|{{.State.OOMKilled}}|{{.RestartCount}}",
                name,
            )
            .strip()
            .split("|")
        )
        health, oom, restarts = state
        containers.append(
            {
                "service": name.removeprefix(project + "-").removesuffix("-1"),
                "cpu": item["CPUPerc"],
                "memory": item["MemUsage"],
                "memory_percent": item["MemPerc"],
                "health": health,
                "oom_killed": oom == "true",
                "restarts": int(restarts),
            }
        )
    approval = docker(
        "exec", f"{project}-api-1", "printenv", "PRESENSI_WEB_CAPTURE_APPROVED"
    ).strip()
    if approval not in {"true", "false"}:
        raise ValueError("Unknown capture approval state")
    return {
        "sampled_at": datetime.now(UTC).isoformat(),
        "capture_approved": approval == "true",
        "containers": containers,
        "inference": summarize_metrics(
            json.loads(
                docker("exec", f"{project}-ai-service-1", "python", "-c", METRICS_PROBE)
            )
        ),
    }


def assess(report: dict[str, Any]) -> list[dict[str, str]]:
    """Operational warning thresholds, not a measured capacity SLA."""
    alerts: list[dict[str, str]] = []
    for item in report["containers"]:
        service = item["service"]
        if item["health"] != "healthy" or item["oom_killed"]:
            alerts.append({"service": service, "code": "container_unhealthy"})
        memory = float(item["memory_percent"].removesuffix("%"))
        if not 0 <= memory <= 100:
            raise ValueError("Invalid memory percentage")
        if memory >= 85:
            alerts.append({"service": service, "code": "memory_high"})
    inference = report["inference"]
    if report["capture_approved"] and inference["status"] != "ready":
        alerts.append({"service": "ai-service", "code": "inference_unavailable"})
    return alerts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="presensi-web-central")
    args = parser.parse_args()
    try:
        report = snapshot(args.project)
        alerts = assess(report)
        report["alerts"] = alerts
        print(json.dumps(report, indent=2, allow_nan=False))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print('{"status":"snapshot_failed"}')
        return 2
    return int(bool(alerts))


if __name__ == "__main__":
    raise SystemExit(main())
