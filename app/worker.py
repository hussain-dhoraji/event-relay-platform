from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Callable, List, Optional, Tuple

import httpx

from app.models import DeliveryResult, EventStatus, RelayEvent
from app.storage import EventRepository
from app.telemetry import MetricsRegistry, traced_span

TransportFn = Callable[[str, dict, dict, float], Tuple[int, str]]


def default_http_transport(url: str, payload: dict, headers: dict, timeout: float) -> Tuple[int, str]:
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(url, json=payload, headers=headers)
        return resp.status_code, resp.text[:250]


class DeliveryWorker:
    """Dispatches outbox events with exponential backoff and Dead-Letter Queue routing."""

    def __init__(
        self,
        repo: EventRepository,
        metrics: MetricsRegistry,
        signing_secret: str,
        base_backoff_seconds: float = 0.5,
        timeout_seconds: float = 5.0,
        transport: Optional[TransportFn] = None,
    ) -> None:
        self.repo = repo
        self.metrics = metrics
        self.signing_secret = signing_secret
        self.base_backoff_seconds = base_backoff_seconds
        self.timeout_seconds = timeout_seconds
        self.transport = transport or default_http_transport

    def _sign(self, payload: dict) -> str:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hmac.new(self.signing_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()

    def deliver_one(self, event: RelayEvent) -> DeliveryResult:
        started = time.perf_counter()
        attempt_num = event.attempts + 1
        headers = {
            "X-Relay-Event-Id": event.id,
            "X-Relay-Event-Type": event.event_type,
            "X-Relay-Idempotency-Key": event.idempotency_key,
            "X-Relay-Signature": f"sha256={self._sign(event.payload)}",
        }
        with traced_span("worker.deliver_event", {"event.id": event.id, "tenant.id": event.tenant_id}):
            try:
                status_code, body = self.transport(
                    event.target_url,
                    event.payload,
                    headers,
                    self.timeout_seconds,
                )
                latency_ms = (time.perf_counter() - started) * 1000.0
                if 200 <= status_code < 300:
                    self.repo.mark_delivered(event.id, attempt_num)
                    self.metrics.record_delivery("delivered")
                    return DeliveryResult(
                        event_id=event.id,
                        success=True,
                        status_code=status_code,
                        latency_ms=latency_ms,
                        final_status=EventStatus.DELIVERED.value,
                    )
                err_msg = f"HTTP {status_code}: {body}"
            except Exception as exc:
                latency_ms = (time.perf_counter() - started) * 1000.0
                status_code = None
                err_msg = f"{type(exc).__name__}: {exc}"

            backoff = self.base_backoff_seconds * (2 ** (attempt_num - 1))
            final_status = self.repo.mark_retry_or_dlq(
                event_id=event.id,
                attempts=attempt_num,
                max_retries=event.max_retries,
                error=err_msg,
                backoff_seconds=backoff,
            )
            self.metrics.record_delivery(final_status)
            return DeliveryResult(
                event_id=event.id,
                success=False,
                status_code=status_code,
                error=err_msg,
                latency_ms=latency_ms,
                final_status=final_status,
            )

    def process_due_batch(self, batch_size: int = 25, now_iso: Optional[str] = None) -> List[DeliveryResult]:
        events = self.repo.fetch_due_events(limit=batch_size, now_iso=now_iso)
        results = [self.deliver_one(ev) for ev in events]
        self.metrics.set_status_gauges(self.repo.count_by_status())
        return results
