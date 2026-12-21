"""Unit tests for the amortized sliding-window rate limiter."""

import pytest

from presensi_api.api.security.request_rate_limit import SlidingWindowRateLimiter


def test_allows_up_to_limit_then_denies() -> None:
    limiter = SlidingWindowRateLimiter()
    assert all(
        limiter.allow("device:1", limit=3, now=100.0 + i * 0.01) for i in range(3)
    )
    assert limiter.allow("device:1", limit=3, now=100.05) is False


def test_window_slides_and_keys_are_independent() -> None:
    limiter = SlidingWindowRateLimiter()
    assert limiter.allow("a", limit=1, now=0.0) is True
    assert limiter.allow("a", limit=1, now=30.0) is False
    assert limiter.allow("b", limit=1, now=30.0) is True
    assert limiter.allow("a", limit=1, now=61.0) is True


def test_retry_seconds_round_up_and_denials_do_not_extend_the_window() -> None:
    limiter = SlidingWindowRateLimiter()
    assert limiter.reserve("read", limit=1, now=0) == 0
    assert limiter.reserve("read", limit=1, now=10.2) == 50
    assert limiter.reserve("read", limit=1, now=59.9) == 1
    assert limiter.reserve("read", limit=1, now=60) == 0


def test_expired_keys_are_eventually_evicted() -> None:
    limiter = SlidingWindowRateLimiter()
    for i in range(300):
        limiter.allow(f"device:{i}", limit=1, now=0.0)
    assert len(limiter._requests) == 300
    # Far-future traffic triggers amortized sweeps that drop empty buckets.
    for i in range(300):
        limiter.allow(f"device:{i}", limit=1, now=61.0)
    assert len(limiter._requests) <= 300
    assert all(len(bucket) == 1 for bucket in limiter._requests.values())


def test_paced_preview_stays_inside_window_after_face_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    monkeypatch.setattr(
        "presensi_api.api.security.request_rate_limit.monotonic", lambda: now
    )
    limiter = SlidingWindowRateLimiter()
    for _ in range(60):
        assert limiter.reserve("preview", limit=12) == 0
        now += limiter.pacing_seconds("preview", limit=12) + 0.5


def test_burst_then_quiet_keeps_only_live_buckets() -> None:
    limiter = SlidingWindowRateLimiter()
    limiter.allow("steady", limit=1000, now=0.0)
    for i in range(200):
        limiter.allow(f"one-shot:{i}", limit=1, now=0.0)
    for _ in range(200):
        limiter.allow("steady", limit=1000, now=61.0)
    assert "steady" in limiter._requests
    assert not any(key.startswith("one-shot:") for key in limiter._requests)


def test_reset_clears_buckets_for_test_isolation() -> None:
    limiter = SlidingWindowRateLimiter()
    assert limiter.allow("login:email:a@example.edu", limit=1, now=0.0) is True
    assert limiter.allow("login:email:a@example.edu", limit=1, now=1.0) is False
    limiter.reset()
    assert limiter.allow("login:email:a@example.edu", limit=1, now=1.0) is True
