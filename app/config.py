from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///event_relay.db")
    redis_url: str = os.getenv("REDIS_URL", "")
    jwt_secret: str = os.getenv("JWT_SECRET", "dev-only-change-in-production-secret-32b")
    jwt_algorithm: str = os.getenv("JWT_ALGORITHM", "HS256")
    rate_limit_per_minute: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "120"))
    max_retries: int = int(os.getenv("MAX_RETRIES", "3"))
    base_backoff_seconds: float = float(os.getenv("BASE_BACKOFF_SECONDS", "0.5"))
    delivery_timeout_seconds: float = float(os.getenv("DELIVERY_TIMEOUT_SECONDS", "5.0"))
    fault_inject_rate: float = float(os.getenv("FAULT_INJECT_RATE", "0.0"))
    service_version: str = os.getenv("SERVICE_VERSION", "1.0.0")
    otel_endpoint: str = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")


def load_settings() -> Settings:
    return Settings(
        database_url=os.getenv("DATABASE_URL", "sqlite:///event_relay.db"),
        redis_url=os.getenv("REDIS_URL", ""),
        jwt_secret=os.getenv("JWT_SECRET", "dev-only-change-in-production-secret-32b"),
        jwt_algorithm=os.getenv("JWT_ALGORITHM", "HS256"),
        rate_limit_per_minute=int(os.getenv("RATE_LIMIT_PER_MINUTE", "120")),
        max_retries=int(os.getenv("MAX_RETRIES", "3")),
        base_backoff_seconds=float(os.getenv("BASE_BACKOFF_SECONDS", "0.5")),
        delivery_timeout_seconds=float(os.getenv("DELIVERY_TIMEOUT_SECONDS", "5.0")),
        fault_inject_rate=float(os.getenv("FAULT_INJECT_RATE", "0.0")),
        service_version=os.getenv("SERVICE_VERSION", "1.0.0"),
        otel_endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
    )
