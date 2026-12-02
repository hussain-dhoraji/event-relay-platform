from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

from app.models import EventStatus, RelayEvent, utc_now_iso

try:
    import psycopg  # type: ignore
    from psycopg.rows import dict_row  # type: ignore
except ImportError:  # pragma: no cover - optional when running SQLite locally
    psycopg = None
    dict_row = None


SCHEMA_SQL_SQLITE = """
CREATE TABLE IF NOT EXISTS relay_events (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    event_type TEXT NOT NULL,
    target_url TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    next_attempt_at TEXT NOT NULL,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(tenant_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS outbox_queue (
    outbox_id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    published INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(event_id) REFERENCES relay_events(id)
);

CREATE INDEX IF NOT EXISTS idx_relay_events_status_next
    ON relay_events(status, next_attempt_at);
"""

SCHEMA_SQL_POSTGRES = """
CREATE TABLE IF NOT EXISTS relay_events (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    event_type TEXT NOT NULL,
    target_url TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    next_attempt_at TEXT NOT NULL,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(tenant_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS outbox_queue (
    outbox_id BIGSERIAL PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE REFERENCES relay_events(id),
    published SMALLINT NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_relay_events_status_next
    ON relay_events(status, next_attempt_at);
"""


def _row_to_event(row: Dict[str, Any]) -> RelayEvent:
    return RelayEvent(
        id=row["id"],
        tenant_id=row["tenant_id"],
        idempotency_key=row["idempotency_key"],
        event_type=row["event_type"],
        target_url=row["target_url"],
        payload=json.loads(row["payload_json"]),
        status=row["status"],
        attempts=int(row["attempts"]),
        max_retries=int(row["max_retries"]),
        next_attempt_at=row["next_attempt_at"],
        last_error=row["last_error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class EventRepository:
    """Transactional outbox repository supporting PostgreSQL and SQLite."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.is_postgres = database_url.startswith("postgres://") or database_url.startswith("postgresql://")
        self._lock = threading.RLock()
        self._sqlite_conn: Optional[sqlite3.Connection] = None

        if self.is_postgres:
            if psycopg is None:
                raise RuntimeError("psycopg is required for PostgreSQL DATABASE_URL")
        else:
            path = database_url.replace("sqlite:///", "", 1) if database_url.startswith("sqlite:///") else database_url
            self._sqlite_conn = sqlite3.connect(path, check_same_thread=False)
            self._sqlite_conn.row_factory = sqlite3.Row

        self.init_schema()

    def _ph(self) -> str:
        return "%s" if self.is_postgres else "?"

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        if self.is_postgres:
            assert psycopg is not None
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                with conn.cursor() as cur:
                    yield cur
                conn.commit()
        else:
            assert self._sqlite_conn is not None
            with self._lock:
                cur = self._sqlite_conn.cursor()
                try:
                    yield cur
                    self._sqlite_conn.commit()
                except Exception:
                    self._sqlite_conn.rollback()
                    raise

    def init_schema(self) -> None:
        sql = SCHEMA_SQL_POSTGRES if self.is_postgres else SCHEMA_SQL_SQLITE
        with self._tx() as cur:
            for stmt in [s.strip() for s in sql.split(";") if s.strip()]:
                cur.execute(stmt)

    def ping(self) -> bool:
        with self._tx() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone() is not None

    def create_event_with_outbox(
        self,
        tenant_id: str,
        idempotency_key: str,
        event_type: str,
        target_url: str,
        payload: Dict[str, Any],
        max_retries: int = 3,
    ) -> Tuple[RelayEvent, bool]:
        """Atomically persist event + outbox entry. Returns (event, created)."""
        p = self._ph()
        now = utc_now_iso()
        event_id = str(uuid.uuid4())
        payload_json = json.dumps(payload, sort_keys=True)

        with self._tx() as cur:
            cur.execute(
                f"SELECT * FROM relay_events WHERE tenant_id = {p} AND idempotency_key = {p}",
                (tenant_id, idempotency_key),
            )
            existing = cur.fetchone()
            if existing is not None:
                return _row_to_event(dict(existing)), False

            cur.execute(
                f"""
                INSERT INTO relay_events (
                    id, tenant_id, idempotency_key, event_type, target_url,
                    payload_json, status, attempts, max_retries,
                    next_attempt_at, last_error, created_at, updated_at
                ) VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}, 0, {p}, {p}, NULL, {p}, {p})
                """,
                (
                    event_id,
                    tenant_id,
                    idempotency_key,
                    event_type,
                    target_url,
                    payload_json,
                    EventStatus.PENDING.value,
                    max_retries,
                    now,
                    now,
                    now,
                ),
            )
            cur.execute(
                f"INSERT INTO outbox_queue (event_id, published, created_at) VALUES ({p}, 0, {p})",
                (event_id, now),
            )

        return (
            RelayEvent(
                id=event_id,
                tenant_id=tenant_id,
                idempotency_key=idempotency_key,
                event_type=event_type,
                target_url=target_url,
                payload=payload,
                status=EventStatus.PENDING.value,
                attempts=0,
                max_retries=max_retries,
                next_attempt_at=now,
                last_error=None,
                created_at=now,
                updated_at=now,
            ),
            True,
        )

    def get_event(self, event_id: str, tenant_id: Optional[str] = None) -> Optional[RelayEvent]:
        p = self._ph()
        with self._tx() as cur:
            if tenant_id is not None:
                cur.execute(
                    f"SELECT * FROM relay_events WHERE id = {p} AND tenant_id = {p}",
                    (event_id, tenant_id),
                )
            else:
                cur.execute(f"SELECT * FROM relay_events WHERE id = {p}", (event_id,))
            row = cur.fetchone()
            return _row_to_event(dict(row)) if row else None

    def fetch_due_events(self, limit: int = 25, now_iso: Optional[str] = None) -> List[RelayEvent]:
        p = self._ph()
        cutoff = now_iso or utc_now_iso()
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT * FROM relay_events
                WHERE status IN ({p}, {p}) AND next_attempt_at <= {p}
                ORDER BY next_attempt_at ASC
                LIMIT {p}
                """,
                (EventStatus.PENDING.value, EventStatus.RETRYING.value, cutoff, limit),
            )
            rows = cur.fetchall()
            return [_row_to_event(dict(r)) for r in rows]

    def mark_delivered(self, event_id: str, attempts: int) -> None:
        p = self._ph()
        now = utc_now_iso()
        with self._tx() as cur:
            cur.execute(
                f"""
                UPDATE relay_events
                SET status = {p}, attempts = {p}, last_error = NULL, updated_at = {p}
                WHERE id = {p}
                """,
                (EventStatus.DELIVERED.value, attempts, now, event_id),
            )
            cur.execute(f"UPDATE outbox_queue SET published = 1 WHERE event_id = {p}", (event_id,))

    def mark_retry_or_dlq(
        self,
        event_id: str,
        attempts: int,
        max_retries: int,
        error: str,
        backoff_seconds: float,
    ) -> str:
        p = self._ph()
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        if attempts >= max_retries:
            new_status = EventStatus.DEAD_LETTERED.value
            next_at = now
        else:
            new_status = EventStatus.RETRYING.value
            next_at = (now_dt + timedelta(seconds=backoff_seconds)).isoformat()

        with self._tx() as cur:
            cur.execute(
                f"""
                UPDATE relay_events
                SET status = {p}, attempts = {p}, next_attempt_at = {p}, last_error = {p}, updated_at = {p}
                WHERE id = {p}
                """,
                (new_status, attempts, next_at, error[:500], now, event_id),
            )
        return new_status

    def list_dlq(self, tenant_id: Optional[str] = None, limit: int = 50) -> List[RelayEvent]:
        p = self._ph()
        with self._tx() as cur:
            if tenant_id is not None:
                cur.execute(
                    f"""
                    SELECT * FROM relay_events
                    WHERE status = {p} AND tenant_id = {p}
                    ORDER BY updated_at DESC LIMIT {p}
                    """,
                    (EventStatus.DEAD_LETTERED.value, tenant_id, limit),
                )
            else:
                cur.execute(
                    f"""
                    SELECT * FROM relay_events
                    WHERE status = {p}
                    ORDER BY updated_at DESC LIMIT {p}
                    """,
                    (EventStatus.DEAD_LETTERED.value, limit),
                )
            return [_row_to_event(dict(r)) for r in cur.fetchall()]

    def replay_dlq_event(self, event_id: str, tenant_id: str) -> Optional[RelayEvent]:
        p = self._ph()
        now = utc_now_iso()
        with self._tx() as cur:
            cur.execute(
                f"""
                SELECT * FROM relay_events
                WHERE id = {p} AND tenant_id = {p} AND status = {p}
                """,
                (event_id, tenant_id, EventStatus.DEAD_LETTERED.value),
            )
            row = cur.fetchone()
            if row is None:
                return None
            cur.execute(
                f"""
                UPDATE relay_events
                SET status = {p}, attempts = 0, next_attempt_at = {p}, last_error = NULL, updated_at = {p}
                WHERE id = {p}
                """,
                (EventStatus.PENDING.value, now, now, event_id),
            )
            cur.execute(f"UPDATE outbox_queue SET published = 0 WHERE event_id = {p}", (event_id,))
        return self.get_event(event_id, tenant_id=tenant_id)

    def count_by_status(self) -> Dict[str, int]:
        counts = {s.value: 0 for s in EventStatus}
        with self._tx() as cur:
            cur.execute("SELECT status, COUNT(*) AS cnt FROM relay_events GROUP BY status")
            for row in cur.fetchall():
                d = dict(row)
                counts[d["status"]] = int(d["cnt"])
        return counts

    def close(self) -> None:
        if self._sqlite_conn is not None:
            self._sqlite_conn.close()
            self._sqlite_conn = None
