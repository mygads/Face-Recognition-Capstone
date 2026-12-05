"""Smoke the identical-byte TLS benchmark without measuring a performance SLA."""

from transport_benchmark import run, summarize


def test_nearest_rank_percentile() -> None:
    assert summarize([4.0, 1.0, 3.0, 2.0]) == {
        "samples": 4,
        "p50_ms": 2.0,
        "p95_ms": 4.0,
        "max_ms": 4.0,
    }


def test_real_loopback_tls_both_transports() -> None:
    result = run([1, 2], 2, 128)
    assert len(result["results"]) == 2
    for row in result["results"]:
        for transport in ("https", "wss"):
            assert row[transport]["samples"] == row["stations"] * 2
            assert row[transport]["p95_ms"] > 0
