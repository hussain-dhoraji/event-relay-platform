from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone

import jwt

from app.api import create_app
from app.config import Settings
from app.models import EventStatus


def _make_token(secret: str, tenant_id: str = "tenant-acme") -> str:
    return jwt.encode({"tenant_id": tenant_id}, secret, algorithm="HS256")


class TestEventRelayPlatform(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        db_url = os.getenv("TEST_DATABASE_URL", f"sqlite:///{os.path.join(self.tmpdir.name, 'test.db')}")
        redis_url = os.getenv("TEST_REDIS_URL", "")
        self.secret = "unit-test-jwt-secret-32-bytes-long!"
        self.sent_calls = []

        def fake_transport(url, payload, headers, timeout):
            self.sent_calls.append((url, payload, headers))
            if "fail" in url:
                return 502, "upstream bad gateway"
            return 200, "ok"

        self.settings = Settings(
            database_url=db_url,
            redis_url=redis_url,
            jwt_secret=self.secret,
            rate_limit_per_minute=5,
            max_retries=2,
            base_backoff_seconds=0.0,
        )
        self.app = create_app(settings=self.settings, transport=fake_transport)
        self.client = self.app.test_client()
        self.tenant_id = f"tenant-{uuid.uuid4().hex[:8]}"
        self.token = _make_token(self.secret, tenant_id=self.tenant_id)
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Idempotency-Key": f"idem-{uuid.uuid4().hex[:8]}",
        }

    def tearDown(self) -> None:
        self.app.config["REPO"].close()
        self.tmpdir.cleanup()

    def test_health_and_readiness_probes(self) -> None:
        h = self.client.get("/healthz")
        r = self.client.get("/readyz")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "ready")

    def test_auth_required_and_idempotency_deduplication(self) -> None:
        unauth = self.client.post("/v1/events", json={})
        self.assertEqual(unauth.status_code, 401)

        body = {
            "event_type": "order.created",
            "target_url": "https://hooks.example.com/ok",
            "payload": {"order_id": "ord-42", "amount": 99},
        }
        r1 = self.client.post("/v1/events", headers=self.headers, json=body)
        self.assertEqual(r1.status_code, 201)
        ev1 = r1.get_json()["event"]
        self.assertFalse(r1.get_json()["idempotent_replay"])

        r2 = self.client.post("/v1/events", headers=self.headers, json=body)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.get_json()["idempotent_replay"])
        self.assertEqual(r2.get_json()["event"]["id"], ev1["id"])

    def test_delivery_signing_and_status_transition(self) -> None:
        body = {
            "event_type": "cert.expiring",
            "target_url": "https://hooks.example.com/ok",
            "payload": {"host": "api.internal", "days_left": 7},
        }
        res = self.client.post(
            "/v1/events",
            headers={"Authorization": f"Bearer {self.token}", "Idempotency-Key": "idem-deliver"},
            json=body,
        )
        ev_id = res.get_json()["event"]["id"]

        flush = self.client.post("/v1/worker/flush", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(flush.status_code, 200)
        self.assertGreaterEqual(flush.get_json()["processed"], 1)
        self.assertTrue(any(c[2]["X-Relay-Event-Id"] == ev_id and c[2]["X-Relay-Signature"].startswith("sha256=") for c in self.sent_calls))

        fetched = self.client.get(f"/v1/events/{ev_id}", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(fetched.get_json()["event"]["status"], EventStatus.DELIVERED.value)

    def test_retry_exhaustion_routes_to_dlq_and_replay_recovers(self) -> None:
        body = {
            "event_type": "payment.failed",
            "target_url": "https://hooks.example.com/fail",
            "payload": {"tx": "tx-999"},
        }
        res = self.client.post(
            "/v1/events",
            headers={"Authorization": f"Bearer {self.token}", "Idempotency-Key": "idem-dlq"},
            json=body,
        )
        ev_id = res.get_json()["event"]["id"]
        worker = self.app.config["WORKER"]

        future = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
        r1 = {r.event_id: r for r in worker.process_due_batch(now_iso=future)}
        self.assertEqual(r1[ev_id].final_status, EventStatus.RETRYING.value)

        r2 = {r.event_id: r for r in worker.process_due_batch(now_iso=future)}
        self.assertEqual(r2[ev_id].final_status, EventStatus.DEAD_LETTERED.value)

        dlq = self.client.get("/v1/dlq", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(dlq.get_json()["count"], 1)
        self.assertEqual(dlq.get_json()["events"][0]["id"], ev_id)

        replay = self.client.post(
            f"/v1/dlq/{ev_id}/replay",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(replay.status_code, 202)
        self.assertEqual(replay.get_json()["event"]["status"], EventStatus.PENDING.value)

    def test_rate_limiting_and_prometheus_metrics(self) -> None:
        for i in range(5):
            r = self.client.post(
                "/v1/events",
                headers={"Authorization": f"Bearer {self.token}", "Idempotency-Key": f"rl-{i}"},
                json={
                    "event_type": "ping",
                    "target_url": "https://hooks.example.com/ok",
                    "payload": {"seq": i},
                },
            )
            self.assertEqual(r.status_code, 201)

        blocked = self.client.post(
            "/v1/events",
            headers={"Authorization": f"Bearer {self.token}", "Idempotency-Key": "rl-overflow"},
            json={
                "event_type": "ping",
                "target_url": "https://hooks.example.com/ok",
                "payload": {"seq": 99},
            },
        )
        self.assertEqual(blocked.status_code, 429)

        metrics_resp = self.client.get("/metrics")
        self.assertEqual(metrics_resp.status_code, 200)
        text = metrics_resp.get_data(as_text=True)
        self.assertIn("http_requests_total", text)
        self.assertIn("http_request_duration_seconds_bucket", text)
        self.assertIn("relay_rate_limited_total", text)
        self.assertIn("relay_events_dead_lettered", text)

    def test_fault_injection_triggers_500_for_canary_rollback(self) -> None:
        faulty_app = create_app(
            settings=Settings(
                database_url=f"sqlite:///{os.path.join(self.tmpdir.name, 'faulty.db')}",
                jwt_secret=self.secret,
                fault_inject_rate=1.0,
            )
        )
        try:
            resp = faulty_app.test_client().post("/v1/events", headers=self.headers, json={})
            self.assertEqual(resp.status_code, 500)
        finally:
            faulty_app.config["REPO"].close()


if __name__ == "__main__":
    unittest.main()
