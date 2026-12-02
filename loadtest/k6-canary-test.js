import http from "k6/http";
import { check, sleep } from "k6";

export const options = {
  stages: [
    { duration: "15s", target: 20 },
    { duration: "30s", target: 50 },
    { duration: "10s", target: 0 },
  ],
  thresholds: {
    http_req_failed: ["rate<0.01"],
    http_req_duration: ["p(95)<200"],
  },
};

const BASE_URL = __ENV.BASE_URL || "http://localhost:8080";
const JWT_TOKEN = __ENV.JWT_TOKEN || "";

export default function () {
  const res = http.get(`${BASE_URL}/healthz`);
  check(res, { "healthz 200": (r) => r.status === 200 });

  if (JWT_TOKEN) {
    const payload = JSON.stringify({
      event_type: "canary.probe",
      target_url: "https://httpbin.org/status/200",
      payload: { vu: __VU, iter: __ITER },
    });
    const postRes = http.post(`${BASE_URL}/v1/events`, payload, {
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${JWT_TOKEN}`,
        "Idempotency-Key": `k6-${__VU}-${__ITER}-${Date.now()}`,
      },
    });
    check(postRes, {
      "event accepted (200/201/429)": (r) => [200, 201, 429].includes(r.status),
    });
  }
  sleep(0.1);
}
