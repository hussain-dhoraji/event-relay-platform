from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Dict, Tuple

try:
    import redis  # type: ignore
except ImportError:  # pragma: no cover - optional when running without Redis
    redis = None


class TenantRateLimiter:
    """Sliding-window per-tenant rate limiter backed by Redis or in-memory state."""

    def __init__(self, limit_per_minute: int = 120, redis_url: str = "") -> None:
        self.limit_per_minute = max(1, limit_per_minute)
        self.window_seconds = 60.0
        self._lock = threading.Lock()
        self._buckets: Dict[str, Deque[float]] = {}
        self._redis = None
        if redis_url and redis is not None:
            self._redis = redis.Redis.from_url(redis_url, decode_responses=True)

    def ping(self) -> bool:
        if self._redis is None:
            return True
        return bool(self._redis.ping())

    def allow(self, tenant_id: str) -> Tuple[bool, int]:
        """Return (allowed, remaining_quota) for the current 60s window."""
        now = time.time()
        if self._redis is not None:
            key = f"relay:ratelimit:{tenant_id}"
            cutoff = now - self.window_seconds
            pipe = self._redis.pipeline()
            pipe.zremrangebyscore(key, 0, cutoff)
            pipe.zcard(key)
            _, current_count = pipe.execute()
            if current_count >= self.limit_per_minute:
                return False, 0
            pipe = self._redis.pipeline()
            pipe.zadd(key, {f"{now}:{time.time_ns()}": now})
            pipe.expire(key, int(self.window_seconds) + 5)
            pipe.execute()
            return True, max(0, self.limit_per_minute - int(current_count) - 1)

        with self._lock:
            q = self._buckets.setdefault(tenant_id, deque())
            cutoff = now - self.window_seconds
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.limit_per_minute:
                return False, 0
            q.append(now)
            return True, max(0, self.limit_per_minute - len(q))
