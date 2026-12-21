"""Single-instance per-key sliding-window rate limiter and in-flight concurrency guard.

Deployment boundary:
- Intentionally in-process (no Redis dependency in the SQLite single-instance MVP).
- Thread-safe via an internal lock; enforces per-key RPM and active concurrency ceilings.
- Multi-instance distributed rate limiting is explicitly out of scope for v0.1.0.
"""

from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass

from sentinel.core.exceptions import RateLimitError


@dataclass(frozen=True, slots=True)
class RateLimitHeaders:
    limit_rpm: int
    remaining_rpm: int
    reset_seconds: int
    active_concurrency: int
    max_concurrency: int

    def to_http_headers(self) -> dict[str, str]:
        return {
            "X-RateLimit-Limit": str(self.limit_rpm),
            "X-RateLimit-Remaining": str(self.remaining_rpm),
            "X-RateLimit-Reset": str(self.reset_seconds),
            "X-Concurrency-Limit": str(self.max_concurrency),
            "X-Concurrency-Active": str(self.active_concurrency),
        }


class ConcurrencyLease:
    """RAII lease releasing an API key's in-flight concurrency slot exactly once."""

    def __init__(
        self,
        limiter: RateLimitService,
        api_key_id: str,
        headers: RateLimitHeaders,
    ) -> None:
        self._limiter = limiter
        self._api_key_id = api_key_id
        self.headers = headers
        self._released = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._limiter._release_concurrency(self._api_key_id)

    def __enter__(self) -> ConcurrencyLease:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


class RateLimitService:
    """Thread-safe single-instance RPM + concurrency admission controller."""

    def __init__(
        self,
        *,
        default_rpm: int,
        default_max_concurrency: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._default_rpm = default_rpm
        self._default_max_concurrency = default_max_concurrency
        self._window_seconds = window_seconds
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._timestamps: dict[str, deque[float]] = defaultdict(deque)
        self._in_flight: dict[str, int] = defaultdict(int)

    def acquire(
        self,
        api_key_id: str,
        *,
        rpm_override: int | None = None,
        max_concurrency_override: int | None = None,
    ) -> ConcurrencyLease:
        """Atomically verify concurrency and RPM limits, returning a lease to hold during work."""
        rpm_limit = rpm_override if rpm_override is not None else self._default_rpm
        conc_limit = (
            max_concurrency_override
            if max_concurrency_override is not None
            else self._default_max_concurrency
        )

        with self._lock:
            now = self._clock()
            cutoff = now - self._window_seconds
            bucket = self._timestamps[api_key_id]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            # Check concurrency first so rejected bursts don't consume RPM tokens unnecessarily
            current_in_flight = self._in_flight[api_key_id]
            if current_in_flight >= conc_limit:
                raise RateLimitError(
                    f"Maximum concurrent in-flight requests ({conc_limit}) exceeded for API key",
                    retry_after_seconds=1,
                    limit_type="max_concurrency",
                )

            if len(bucket) >= rpm_limit:
                oldest = bucket[0]
                retry_after = max(1, math.ceil((oldest + self._window_seconds) - now))
                raise RateLimitError(
                    f"Rate limit of {rpm_limit} requests per minute exceeded for API key",
                    retry_after_seconds=retry_after,
                    limit_type="requests_per_minute",
                )

            bucket.append(now)
            self._in_flight[api_key_id] = current_in_flight + 1
            remaining = max(0, rpm_limit - len(bucket))
            reset_secs = (
                max(1, math.ceil((bucket[0] + self._window_seconds) - now))
                if bucket
                else int(self._window_seconds)
            )
            headers = RateLimitHeaders(
                limit_rpm=rpm_limit,
                remaining_rpm=remaining,
                reset_seconds=reset_secs,
                active_concurrency=self._in_flight[api_key_id],
                max_concurrency=conc_limit,
            )
            return ConcurrencyLease(self, api_key_id, headers)

    def _release_concurrency(self, api_key_id: str) -> None:
        with self._lock:
            current = self._in_flight.get(api_key_id, 0)
            if current <= 1:
                self._in_flight.pop(api_key_id, None)
            else:
                self._in_flight[api_key_id] = current - 1
