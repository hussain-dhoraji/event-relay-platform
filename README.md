# event-relay-platform

Resilient webhook and event delivery platform built with **Python (Flask), PostgreSQL transactional outbox, Redis rate limiting, Prometheus/Grafana SLO burn-rate alerting, Argo Rollouts canary auto-rollback, k6 load testing, and modular AWS Terraform validated for $0 on LocalStack**.

## Architecture

```mermaid
flowchart LR
    Client[API Client + JWT + Idempotency-Key] --> API[event-relay REST API]
    API --> RL[(Redis Sliding-Window Rate Limiter)]
    API --> PG[(PostgreSQL + Transactional Outbox)]
    PG --> Worker[Delivery Worker + HMAC Signing + Exp Backoff]
    Worker -->|2xx| Target[Webhook Receiver]
    Worker -->|Retries Exhausted| DLQ[Dead-Letter Queue + Replay API]
    API --> Prom[Prometheus /metrics]
    Prom --> Graf[Grafana 99.9% SLO Dashboard]
    Prom --> Argo[Argo Rollouts Canary Analysis & Auto-Rollback]
```

## Key Engineering Features

- **Backend Reliability:** HS256 JWT authentication, `Idempotency-Key` deduplication, atomic transactional outbox persistence (`PostgreSQL` in prod/CI, `SQLite` for zero-setup unit tests), HMAC-SHA256 webhook payload signing, exponential backoff retries, and a Dead-Letter Queue (DLQ) with `POST /v1/dlq/{id}/replay`.
- **Per-Tenant Rate Limiting:** Sliding-window Redis rate limiter (`429 Too Many Requests` + `X-RateLimit-Remaining` header).
- **SRE Observability & SLOs:** Prometheus `/metrics` histogram & counters, OpenTelemetry tracing hooks, Grafana SLO dashboard (`observability/grafana/event-relay-slo-dashboard.json`), and Google SRE multi-window error-budget burn-rate alert rules (`observability/prometheus/slo-alerts.yaml`).
- **Progressive Delivery & Canary Auto-Rollback:** Hardened non-root Helm chart (`k8s/helm/event-relay/`) using **Argo Rollouts** (`20% -> 50% -> 100%`) gated by Prometheus 5xx error-rate (`< 1%`) and p95 latency (`< 200ms`) `AnalysisTemplate` checks, plus `FAULT_INJECT_RATE` for repeatable rollback drills.
- **$0 Cloud Infrastructure Testing:** Modular AWS Terraform (`terraform/modules/platform`) provisioning VPC, private subnets, encrypted S3 archive bucket, SQS DLQ, Secrets Manager, and least-privilege IAM role—applied and verified in CI against **LocalStack** with **Checkov** security scanning at **$0 AWS cost**.

## Quick Start ($0 Local)

```bash
# Run unit tests locally (no Docker required)
python -m unittest discover -s tests -v

# Run full stack (API + PostgreSQL 16 + Redis 7 + Prometheus + Grafana)
docker compose up --build -d

# Run k6 SLO load test against local stack
k6 run -e BASE_URL=http://localhost:8080 loadtest/k6-canary-test.js
```

## Canary Auto-Rollback Drill

1. Deploy stable release (`FAULT_INJECT_RATE=0.0`) via `k8s/helm/event-relay`.
2. Trigger a canary release with `FAULT_INJECT_RATE=0.05` (5% HTTP 500s) while running `loadtest/k6-canary-test.js`.
3. Argo Rollouts queries Prometheus via `event-relay-slo-gate` (`AnalysisTemplate`), detects 5xx rate `> 0.01`, and automatically aborts and rolls traffic back to the stable ReplicaSet.

## Zero-Cost CI Pipeline (`.github/workflows/ci.yml`)

Every push runs on GitHub Actions free tier:
1. **Unit & Integration Tests:** `pytest` against both SQLite and live **PostgreSQL 16 + Redis 7** service containers.
2. **Terraform + LocalStack + Checkov:** `terraform fmt`, `terraform validate`, full `terraform apply` + `destroy` against **LocalStack**, and **Checkov** IaC security scan.
3. **Container & Helm Security:** Hardened non-root Docker build, **Trivy** vulnerability scan, and `helm lint`.
