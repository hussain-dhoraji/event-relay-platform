from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional


class EventStatus(str, Enum):
    PENDING = "pending"
    DELIVERED = "delivered"
    RETRYING = "retrying"
    DEAD_LETTERED = "dead_lettered"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class RelayEvent:
    id: str
    tenant_id: str
    idempotency_key: str
    event_type: str
    target_url: str
    payload: Dict[str, Any]
    status: str = EventStatus.PENDING.value
    attempts: int = 0
    max_retries: int = 3
    next_attempt_at: str = field(default_factory=utc_now_iso)
    last_error: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DeliveryResult:
    event_id: str
    success: bool
    status_code: Optional[int] = None
    error: Optional[str] = None
    latency_ms: float = 0.0
    final_status: str = EventStatus.PENDING.value
