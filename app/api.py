from __future__ import annotations

import random
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import jwt
from flask import Flask, Response, g, jsonify, request

from app.config import Settings, load_settings
from app.limiter import TenantRateLimiter
from app.storage import EventRepository
from app.telemetry import MetricsRegistry, traced_span
from app.worker import DeliveryWorker, TransportFn


def _is_valid_http_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def create_app(
    settings: Optional[Settings] = None,
    transport: Optional[TransportFn] = None,
) -> Flask:
    cfg = settings or load_settings()
    app = Flask(__name__)

    repo = EventRepository(cfg.database_url)
    limiter = TenantRateLimiter(limit_per_minute=cfg.rate_limit_per_minute, redis_url=cfg.redis_url)
    metrics = MetricsRegistry()
    worker = DeliveryWorker(
        repo=repo,
        metrics=metrics,
        signing_secret=cfg.jwt_secret,
        base_backoff_seconds=cfg.base_backoff_seconds,
        timeout_seconds=cfg.delivery_timeout_seconds,
        transport=transport,
    )

    app.config["SETTINGS"] = cfg
    app.config["REPO"] = repo
    app.config["LIMITER"] = limiter
    app.config["METRICS"] = metrics
    app.config["WORKER"] = worker

    @app.before_request
    def _start_timer() -> None:
        g.req_start = time.perf_counter()

    @app.after_request
    def _record_metrics(response: Response) -> Response:
        route = request.url_rule.rule if request.url_rule else request.path
        if route != "/metrics":
            duration = time.perf_counter() - getattr(g, "req_start", time.perf_counter())
            metrics.record_http(request.method, route, response.status_code, duration)
        return response

    def _authenticate() -> Optional[str]:
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return None
        token = auth_header.split(" ", 1)[1].strip()
        try:
            claims = jwt.decode(token, cfg.jwt_secret, algorithms=[cfg.jwt_algorithm])
            tenant_id = claims.get("tenant_id") or claims.get("sub")
            return str(tenant_id) if tenant_id else None
        except jwt.PyJWTError:
            return None

    @app.get("/healthz")
    def healthz() -> Response:
        return jsonify({"status": "ok", "version": cfg.service_version})

    @app.get("/readyz")
    def readyz() -> Any:
        try:
            db_ok = repo.ping()
            redis_ok = limiter.ping()
            if db_ok and redis_ok:
                return jsonify({"status": "ready", "db": "ok", "rate_limiter": "ok"}), 200
        except Exception as exc:
            return jsonify({"status": "not_ready", "error": str(exc)}), 503
        return jsonify({"status": "not_ready"}), 503

    @app.get("/metrics")
    def prometheus_metrics() -> Response:
        metrics.set_status_gauges(repo.count_by_status())
        return Response(metrics.render_prometheus(), mimetype="text/plain; version=0.0.4")

    @app.post("/v1/events")
    def ingest_event() -> Any:
        # Controlled fault injection for Argo Rollouts canary rollback drills
        if cfg.fault_inject_rate > 0.0 and random.random() < cfg.fault_inject_rate:
            return jsonify({"error": "injected_canary_fault"}), 500

        tenant_id = _authenticate()
        if not tenant_id:
            return jsonify({"error": "unauthorized"}), 401

        allowed, remaining = limiter.allow(tenant_id)
        if not allowed:
            metrics.record_rate_limited(tenant_id)
            return jsonify({"error": "rate_limit_exceeded"}), 429

        idem_key = request.headers.get("Idempotency-Key", "").strip()
        if not idem_key:
            return jsonify({"error": "missing_idempotency_key"}), 400

        body: Dict[str, Any] = request.get_json(silent=True) or {}
        event_type = str(body.get("event_type", "")).strip()
        target_url = str(body.get("target_url", "")).strip()
        payload = body.get("payload")

        if not event_type or not _is_valid_http_url(target_url) or not isinstance(payload, dict):
            return jsonify({"error": "invalid_event_body"}), 400

        with traced_span("api.ingest_event", {"tenant.id": tenant_id, "event.type": event_type}):
            event, created = repo.create_event_with_outbox(
                tenant_id=tenant_id,
                idempotency_key=idem_key,
                event_type=event_type,
                target_url=target_url,
                payload=payload,
                max_retries=cfg.max_retries,
            )

        status_code = 201 if created else 200
        resp = jsonify({"event": event.to_dict(), "idempotent_replay": not created})
        resp.headers["X-RateLimit-Remaining"] = str(remaining)
        return resp, status_code

    @app.get("/v1/events/<event_id>")
    def get_event(event_id: str) -> Any:
        tenant_id = _authenticate()
        if not tenant_id:
            return jsonify({"error": "unauthorized"}), 401
        ev = repo.get_event(event_id, tenant_id=tenant_id)
        if not ev:
            return jsonify({"error": "not_found"}), 404
        return jsonify({"event": ev.to_dict()}), 200

    @app.get("/v1/dlq")
    def list_dlq() -> Any:
        tenant_id = _authenticate()
        if not tenant_id:
            return jsonify({"error": "unauthorized"}), 401
        items = [e.to_dict() for e in repo.list_dlq(tenant_id=tenant_id)]
        return jsonify({"count": len(items), "events": items}), 200

    @app.post("/v1/dlq/<event_id>/replay")
    def replay_dlq(event_id: str) -> Any:
        tenant_id = _authenticate()
        if not tenant_id:
            return jsonify({"error": "unauthorized"}), 401
        ev = repo.replay_dlq_event(event_id, tenant_id=tenant_id)
        if not ev:
            return jsonify({"error": "not_found_in_dlq"}), 404
        return jsonify({"replayed": True, "event": ev.to_dict()}), 202

    @app.post("/v1/worker/flush")
    def flush_worker() -> Any:
        tenant_id = _authenticate()
        if not tenant_id:
            return jsonify({"error": "unauthorized"}), 401
        results = worker.process_due_batch()
        return jsonify({"processed": len(results), "results": [r.__dict__ for r in results]}), 200

    return app


if __name__ == "__main__":  # pragma: no cover
    application = create_app()
    application.run(host="0.0.0.0", port=8080)
