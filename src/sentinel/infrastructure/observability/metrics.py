"""Thread-safe in-process operational metrics backed strictly by real gateway events."""

from __future__ import annotations

import threading
from collections import defaultdict
from typing import Any


class GatewayMetrics:
    """Real-time counters and gauges instrumented across the gateway request path."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests_by_provider_outcome: dict[tuple[str, str], int] = defaultdict(int)
        self._budget_denials: int = 0
        self._rate_limit_denials: int = 0
        self._fallback_successes: int = 0
        self._unknown_outcome_holds: int = 0
        self._stream_disconnects: int = 0
        self._active_streams: int = 0
        self._total_latency_ms: int = 0
        self._completed_latency_samples: int = 0

    def record_request_outcome(
        self,
        *,
        provider: str,
        outcome: str,
        latency_ms: int | None = None,
        fallback_used: bool = False,
    ) -> None:
        with self._lock:
            self._requests_by_provider_outcome[(provider, outcome)] += 1
            if fallback_used and outcome == "completed":
                self._fallback_successes += 1
            if outcome == "budget_denied":
                self._budget_denials += 1
            elif outcome == "rate_limited":
                self._rate_limit_denials += 1
            elif outcome == "unknown_outcome":
                self._unknown_outcome_holds += 1
            elif outcome == "stream_disconnected":
                self._stream_disconnects += 1
                self._unknown_outcome_holds += 1
            if latency_ms is not None and latency_ms >= 0:
                self._total_latency_ms += latency_ms
                self._completed_latency_samples += 1

    def record_rate_limit_denial(self) -> None:
        with self._lock:
            self._rate_limit_denials += 1

    def record_unknown_hold(self) -> None:
        with self._lock:
            self._unknown_outcome_holds += 1

    def inc_active_streams(self) -> None:
        with self._lock:
            self._active_streams += 1

    def dec_active_streams(self) -> None:
        with self._lock:
            self._active_streams = max(0, self._active_streams - 1)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            by_po = {
                f"{provider}:{outcome}": count
                for (provider, outcome), count in sorted(self._requests_by_provider_outcome.items())
            }
            avg_latency = (
                self._total_latency_ms // self._completed_latency_samples
                if self._completed_latency_samples > 0
                else 0
            )
            return {
                "requests_by_provider_outcome": by_po,
                "budget_denials_total": self._budget_denials,
                "rate_limit_denials_total": self._rate_limit_denials,
                "fallback_successes_total": self._fallback_successes,
                "unknown_outcome_holds_total": self._unknown_outcome_holds,
                "stream_disconnects_total": self._stream_disconnects,
                "active_streams": self._active_streams,
                "average_provider_latency_ms": avg_latency,
            }

    def render_prometheus(self) -> str:
        """Render current counters and gauges in Prometheus text exposition format."""
        snap = self.snapshot()
        lines: list[str] = [
            "# HELP sentinel_requests_total Total inference requests by provider and outcome.",
            "# TYPE sentinel_requests_total counter",
        ]
        with self._lock:
            for (provider, outcome), count in sorted(self._requests_by_provider_outcome.items()):
                lines.append(
                    f'sentinel_requests_total{{provider="{provider}",outcome="{outcome}"}} {count}'
                )
        lines.extend(
            [
                "# HELP sentinel_budget_denials_total Requests denied by gateway budgets.",
                "# TYPE sentinel_budget_denials_total counter",
                f"sentinel_budget_denials_total {snap['budget_denials_total']}",
                "# HELP sentinel_rate_limit_denials_total Requests denied by rate limits.",
                "# TYPE sentinel_rate_limit_denials_total counter",
                f"sentinel_rate_limit_denials_total {snap['rate_limit_denials_total']}",
                "# HELP sentinel_fallback_successes_total Requests served by fallback.",
                "# TYPE sentinel_fallback_successes_total counter",
                f"sentinel_fallback_successes_total {snap['fallback_successes_total']}",
                "# HELP sentinel_unknown_outcome_holds_total Unknown-outcome budget holds.",
                "# TYPE sentinel_unknown_outcome_holds_total counter",
                f"sentinel_unknown_outcome_holds_total {snap['unknown_outcome_holds_total']}",
                "# HELP sentinel_stream_disconnects_total Streams closed by client disconnect.",
                "# TYPE sentinel_stream_disconnects_total counter",
                f"sentinel_stream_disconnects_total {snap['stream_disconnects_total']}",
                "# HELP sentinel_active_streams Currently active SSE inference streams.",
                "# TYPE sentinel_active_streams gauge",
                f"sentinel_active_streams {snap['active_streams']}",
            ]
        )
        return "\n".join(lines) + "\n"
