from __future__ import annotations

import threading
from collections import defaultdict
from contextlib import contextmanager
from typing import Dict, Iterator, List, Tuple

try:
    from opentelemetry import trace  # type: ignore
except ImportError:  # pragma: no cover - optional OTel SDK
    trace = None


LATENCY_BUCKETS_SECONDS = (0.01, 0.025, 0.05, 0.1, 0.2, 0.5, 1.0, 2.5, 5.0)


class MetricsRegistry:
    """Zero-dependency Prometheus text-format metrics registry for SLO monitoring."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_requests: Dict[Tuple[str, str, str], int] = defaultdict(int)
        self._http_latency_sum: Dict[Tuple[str, str], float] = defaultdict(float)
        self._http_latency_count: Dict[Tuple[str, str], int] = defaultdict(int)
        self._http_latency_buckets: Dict[Tuple[str, str, float], int] = defaultdict(int)
        self._deliveries: Dict[str, int] = defaultdict(int)
        self._rate_limited: Dict[str, int] = defaultdict(int)
        self._gauges: Dict[str, float] = {
            "relay_events_pending": 0.0,
            "relay_events_retrying": 0.0,
            "relay_events_dead_lettered": 0.0,
            "relay_events_delivered": 0.0,
        }

    def record_http(self, method: str, route: str, status: int, duration_seconds: float) -> None:
        with self._lock:
            self._http_requests[(method, route, str(status))] += 1
            self._http_latency_sum[(method, route)] += duration_seconds
            self._http_latency_count[(method, route)] += 1
            for b in LATENCY_BUCKETS_SECONDS:
                if duration_seconds <= b:
                    self._http_latency_buckets[(method, route, b)] += 1

    def record_delivery(self, outcome: str) -> None:
        with self._lock:
            self._deliveries[outcome] += 1

    def record_rate_limited(self, tenant_id: str) -> None:
        with self._lock:
            self._rate_limited[tenant_id] += 1

    def set_status_gauges(self, status_counts: Dict[str, int]) -> None:
        with self._lock:
            for status, count in status_counts.items():
                self._gauges[f"relay_events_{status}"] = float(count)

    def render_prometheus(self) -> str:
        lines: List[str] = [
            "# HELP http_requests_total Total HTTP requests handled by event-relay.",
            "# TYPE http_requests_total counter",
        ]
        with self._lock:
            for (method, route, status), val in sorted(self._http_requests.items()):
                lines.append(
                    f'http_requests_total{{method="{method}",route="{route}",status="{status}"}} {val}'
                )

            lines.extend(
                [
                    "# HELP http_request_duration_seconds HTTP request latency histogram.",
                    "# TYPE http_request_duration_seconds histogram",
                ]
            )
            for (method, route), count in sorted(self._http_latency_count.items()):
                for b in LATENCY_BUCKETS_SECONDS:
                    c = self._http_latency_buckets[(method, route, b)]
                    lines.append(
                        f'http_request_duration_seconds_bucket{{method="{method}",route="{route}",le="{b}"}} {c}'
                    )
                lines.append(
                    f'http_request_duration_seconds_bucket{{method="{method}",route="{route}",le="+Inf"}} {count}'
                )
                lines.append(
                    f'http_request_duration_seconds_sum{{method="{method}",route="{route}"}} {self._http_latency_sum[(method, route)]:.6f}'
                )
                lines.append(
                    f'http_request_duration_seconds_count{{method="{method}",route="{route}"}} {count}'
                )

            lines.extend(
                [
                    "# HELP relay_deliveries_total Total webhook delivery attempts by outcome.",
                    "# TYPE relay_deliveries_total counter",
                ]
            )
            for outcome, val in sorted(self._deliveries.items()):
                lines.append(f'relay_deliveries_total{{outcome="{outcome}"}} {val}')

            lines.extend(
                [
                    "# HELP relay_rate_limited_total Total requests rejected by per-tenant rate limiting.",
                    "# TYPE relay_rate_limited_total counter",
                ]
            )
            for tenant, val in sorted(self._rate_limited.items()):
                lines.append(f'relay_rate_limited_total{{tenant="{tenant}"}} {val}')

            lines.extend(
                [
                    "# HELP relay_events_dead_lettered Current number of events in Dead-Letter Queue.",
                    "# TYPE relay_events_dead_lettered gauge",
                ]
            )
            for name, val in sorted(self._gauges.items()):
                lines.append(f"{name} {val:.0f}")

        return "\n".join(lines) + "\n"


@contextmanager
def traced_span(name: str, attributes: Dict[str, str] | None = None) -> Iterator[None]:
    """Create an OpenTelemetry span if SDK is active, otherwise zero-overhead no-op."""
    if trace is None:
        yield
        return
    tracer = trace.get_tracer("event-relay-platform")
    with tracer.start_as_current_span(name) as span:
        if attributes:
            for k, v in attributes.items():
                span.set_attribute(k, v)
        yield
