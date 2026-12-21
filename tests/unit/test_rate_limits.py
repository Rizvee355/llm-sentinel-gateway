"""Unit tests for single-instance sliding-window RPM and concurrency admission controls."""

from __future__ import annotations

import pytest

from sentinel.core.exceptions import RateLimitError
from sentinel.modules.rate_limits import RateLimitService


@pytest.mark.unit
def test_sliding_window_rpm_and_window_recovery() -> None:
    now = [100.0]
    limiter = RateLimitService(
        default_rpm=2,
        default_max_concurrency=5,
        window_seconds=60.0,
        clock=lambda: now[0],
    )

    with limiter.acquire("key_1") as lease1:
        assert lease1.headers.remaining_rpm == 1
    with limiter.acquire("key_1") as lease2:
        assert lease2.headers.remaining_rpm == 0

    # 3rd request inside 60s window denied with Retry-After
    with pytest.raises(RateLimitError) as exc_info:
        limiter.acquire("key_1")
    assert exc_info.value.retry_after_seconds == 60
    assert exc_info.value.fallback_eligible is False

    # Different key is unaffected
    with limiter.acquire("key_2") as other_lease:
        assert other_lease.headers.remaining_rpm == 1

    # Advance clock past window -> allowed again
    now[0] += 61.0
    with limiter.acquire("key_1") as recovered:
        assert recovered.headers.remaining_rpm == 1


@pytest.mark.unit
def test_concurrency_limit_and_idempotent_lease_release() -> None:
    limiter = RateLimitService(default_rpm=100, default_max_concurrency=2)

    lease1 = limiter.acquire("key_conc")
    lease2 = limiter.acquire("key_conc")
    assert lease2.headers.active_concurrency == 2

    with pytest.raises(RateLimitError) as exc_info:
        limiter.acquire("key_conc")
    assert exc_info.value.details["limit_type"] == "max_concurrency"

    # Releasing twice must be idempotent and not underflow
    lease1.release()
    lease1.release()

    with limiter.acquire("key_conc") as lease3:
        assert lease3.headers.active_concurrency == 2
    lease2.release()
