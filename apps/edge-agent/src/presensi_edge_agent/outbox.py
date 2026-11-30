from __future__ import annotations

import json
import logging
import math
import random
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID

from presensi_edge_agent.logging import log_event

logger = logging.getLogger(__name__)


class OutboxFullError(RuntimeError):
    """Raised when the configured limit for pending events has been reached."""


class OutboxEventConflict(ValueError):
    """Raised when an event id is reused for different content locally."""


@dataclass(frozen=True, slots=True)
class QueuedEvent:
    event_id: UUID
    payload: dict[str, object]
    attempts: int
    last_error_status: int | None = None


_ALLOWED_PAYLOAD_FIELDS = {
    "event_id",
    "device_id",
    "session_id",
    "student_id",
    "outcome",
    "similarity",
    "confidence",
    "margin",
    "liveness_passed",
    "liveness_score",
    "occurred_at",
    "model_name",
    "model_version",
}


class EventOutbox:
    """SQLite idempotent event queue; the schema has no image/vector columns."""

    #: Default cap for poison-pill rows. Dead-letter rows are never retried,
    #: so without a bound a flapping device fills the edge disk over months.
    DEFAULT_MAX_DEAD_LETTER = 5000

    def __init__(
        self, path: str | Path, *, max_pending: int, max_dead_letter: int | None = None
    ) -> None:
        self.path = Path(path)
        if max_pending < 1:
            raise ValueError("max_pending must be positive.")
        self.max_pending = max_pending
        if max_dead_letter is None:
            max_dead_letter = self.DEFAULT_MAX_DEAD_LETTER
        if max_dead_letter < 1:
            raise ValueError("max_dead_letter must be positive.")
        self.max_dead_letter = max_dead_letter
        self._lock = threading.RLock()
        self._capacity_version = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        create_table_sql = """CREATE TABLE IF NOT EXISTS edge_event_outbox (
                queue_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                payload_json TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                last_error_status INTEGER,
                created_at TEXT NOT NULL
            )"""
        self._db.execute(create_table_sql)
        columns = {
            str(row["name"])
            for row in self._db.execute(
                "PRAGMA table_info(edge_event_outbox)"
            ).fetchall()
        }
        if "queue_seq" not in columns:
            # Preserve queue contents when upgrading databases created by the
            # first outbox version, whose ordering used timestamps and UUIDs.
            self._db.execute("BEGIN IMMEDIATE")
            self._db.execute(
                "ALTER TABLE edge_event_outbox RENAME TO edge_event_outbox_legacy"
            )
            self._db.execute(create_table_sql)
            self._db.execute(
                """INSERT INTO edge_event_outbox
                    (event_id, payload_json, attempts, next_attempt_at, status,
                     last_error_status, created_at)
                   SELECT event_id, payload_json, attempts, next_attempt_at, status,
                          last_error_status, created_at
                   FROM edge_event_outbox_legacy
                   ORDER BY created_at, event_id"""
            )
            self._db.execute("DROP TABLE edge_event_outbox_legacy")
            self._db.commit()
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS ix_edge_event_outbox_due "
            "ON edge_event_outbox(status, queue_seq)"
        )
        self._db.commit()
        self._apply_startup_dead_letter_cap()

    def _apply_startup_dead_letter_cap(self) -> None:
        # A restart can load a smaller cap. Avoid a write transaction if
        # the persisted terminal rows already comply.
        with self._lock, self._db:
            overflow = self._db.execute(
                "SELECT 1 FROM edge_event_outbox WHERE status = 'dead_letter' "
                "LIMIT 1 OFFSET ?",
                (self.max_dead_letter,),
            ).fetchone()
            if overflow is not None:
                self._trim_dead_letter()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @staticmethod
    def _payload_json(payload: dict[str, object]) -> tuple[str, str]:
        if set(payload) != _ALLOWED_PAYLOAD_FIELDS:
            raise ValueError("Outbox accepts only the recognition event contract.")
        try:
            event_id = UUID(str(payload["event_id"]))
            encoded = json.dumps(
                payload, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Recognition event cannot be serialized safely.") from exc
        return str(event_id), encoded

    def enqueue(self, payload: dict[str, object]) -> UUID:
        event_id_text, encoded = self._payload_json(payload)
        now = datetime.now(UTC).isoformat()
        with self._lock, self._db:
            # Serialize capacity and deduplication checks across SQLite connections.
            self._db.execute("BEGIN IMMEDIATE")
            current = self._db.execute(
                "SELECT payload_json FROM edge_event_outbox WHERE event_id = ?",
                (event_id_text,),
            ).fetchone()
            if current is not None:
                if current["payload_json"] != encoded:
                    raise OutboxEventConflict(
                        "An event id has different queued content."
                    )
                return UUID(event_id_text)
            count = self._db.execute(
                "SELECT count(*) FROM edge_event_outbox WHERE status = 'pending'"
            ).fetchone()[0]
            if int(count) >= self.max_pending:
                raise OutboxFullError("Pending event queue is full.")
            self._db.execute(
                "INSERT INTO edge_event_outbox "
                "(event_id, payload_json, next_attempt_at, created_at) "
                "VALUES (?, ?, ?, ?)",
                (event_id_text, encoded, now, now),
            )
        return UUID(event_id_text)

    def due(self, *, now: datetime | None = None, limit: int = 50) -> list[QueuedEvent]:
        if limit < 1:
            raise ValueError("limit must be positive.")
        timestamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
        with self._lock:
            head = self._db.execute(
                "SELECT next_attempt_at FROM edge_event_outbox "
                "WHERE status = 'pending' ORDER BY queue_seq LIMIT 1"
            ).fetchone()
            if head is None or str(head["next_attempt_at"]) > timestamp:
                # Head-of-line backoff (or an empty queue): return without
                # parsing any payloads. FIFO order is still preserved because
                # later events are never skipped ahead of the head event.
                return []
            rows = self._db.execute(
                "SELECT event_id, payload_json, attempts, next_attempt_at, "
                "last_error_status "
                "FROM edge_event_outbox WHERE status = 'pending' "
                "ORDER BY queue_seq LIMIT ?",
                (limit,),
            ).fetchall()
        result: list[QueuedEvent] = []
        corrupt: list[str] = []
        for row in rows:
            # A retrying head event blocks later events, preserving strict FIFO
            # order instead of skipping ahead while its backoff is in effect.
            if str(row["next_attempt_at"]) > timestamp:
                break
            try:
                payload = json.loads(row["payload_json"])
                if not isinstance(payload, dict):
                    raise ValueError("Outbox row payload is not an object.")
                event_id = UUID(str(row["event_id"]))
                attempts = int(row["attempts"])
                last_status = row["last_error_status"]
                last_error_status = None if last_status is None else int(last_status)
            except (TypeError, ValueError) as exc:
                # A stored row that no longer decodes (disk corruption, manual
                # tampering, legacy junk) must never poison the whole queue:
                # quarantine it as a dead letter and keep draining the rest.
                # Without this, every sync cycle raises here and all pending
                # events behind the bad row stall forever.
                corrupt.append(str(row["event_id"]))
                log_event(
                    logger,
                    logging.WARNING,
                    "event_queue_row_quarantined",
                    event_id=str(row["event_id"]),
                    error_type=type(exc).__name__,
                )
                continue
            result.append(
                QueuedEvent(
                    event_id=event_id,
                    payload=cast(dict[str, object], payload),
                    attempts=attempts,
                    last_error_status=last_error_status,
                )
            )
        for event_id_text in corrupt:
            self.dead_letter(event_id_text, status_code=None)
        return result

    @property
    def capacity_version(self) -> int:
        """In-memory hint: this instance may have freed a pending slot."""
        return self._capacity_version

    def acknowledge(self, event_id: UUID) -> None:
        with self._lock:
            with self._db:
                deleted = self._db.execute(
                    "DELETE FROM edge_event_outbox WHERE event_id = ?",
                    (str(event_id),),
                ).rowcount
            if deleted:
                self._capacity_version += 1

    def retry(
        self,
        event_id: UUID,
        *,
        max_delay_seconds: float,
        status_code: int | None,
        retry_after_seconds: float | None = None,
    ) -> None:
        with self._lock, self._db:
            row = self._db.execute(
                "SELECT attempts FROM edge_event_outbox WHERE event_id = ?",
                (str(event_id),),
            ).fetchone()
            if row is None:
                return
            attempts = int(row["attempts"]) + 1
            base_delay = min(float(2 ** min(attempts - 1, 30)), max_delay_seconds)
            # Keep the local jittered backoff; the server's hint is a floor
            # only within the operator-configured retry cap.
            jittered_delay = base_delay * random.uniform(0.8, 1.2)
            if retry_after_seconds is not None and math.isfinite(retry_after_seconds):
                jittered_delay = max(jittered_delay, retry_after_seconds)
            delay = min(jittered_delay, max_delay_seconds)
            next_attempt = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
            self._db.execute(
                "UPDATE edge_event_outbox SET attempts = ?, next_attempt_at = ?, "
                "last_error_status = ? WHERE event_id = ? AND status = 'pending'",
                (attempts, next_attempt, status_code, str(event_id)),
            )

    def dead_letter(self, event_id: UUID | str, *, status_code: int | None) -> None:
        with self._lock:
            with self._db:
                updated = self._db.execute(
                    "UPDATE edge_event_outbox SET status = 'dead_letter', "
                    "last_error_status = ? WHERE event_id = ?",
                    (status_code, str(event_id)),
                ).rowcount
                self._trim_dead_letter()
            if updated:
                self._capacity_version += 1

    def _trim_dead_letter(self) -> None:
        """Drop oldest dead-letter rows beyond the cap (caller holds lock+tx).

        Dead-letter rows are terminal diagnostics, never retried. Keeping only
        the newest N preserves recent failure evidence for the operator while
        bounding edge-disk usage on long-lived lab PCs.
        """
        self._db.execute(
            "DELETE FROM edge_event_outbox WHERE queue_seq IN ("
            "SELECT queue_seq FROM edge_event_outbox "
            "WHERE status = 'dead_letter' ORDER BY queue_seq DESC "
            "LIMIT -1 OFFSET ?)",
            (self.max_dead_letter,),
        )

    def purge_dead_letter(self, *, keep_latest: int | None = None) -> int:
        """Delete dead-letter rows, keeping the newest ``keep_latest``.

        Returns the number of rows removed. Operators call this after
        exporting diagnostics; the automatic trim in :meth:`dead_letter`
        keeps the queue bounded between manual purges.
        """
        keep = self.max_dead_letter if keep_latest is None else keep_latest
        if keep < 0:
            raise ValueError("keep_latest must be non-negative.")
        with self._lock, self._db:
            cursor = self._db.execute(
                "DELETE FROM edge_event_outbox WHERE queue_seq IN ("
                "SELECT queue_seq FROM edge_event_outbox "
                "WHERE status = 'dead_letter' ORDER BY queue_seq DESC "
                "LIMIT -1 OFFSET ?)",
                (keep,),
            )
            return cursor.rowcount if cursor.rowcount is not None else 0

    def counts(self) -> tuple[int, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT status, count(*) AS row_count FROM edge_event_outbox "
                "GROUP BY status"
            ).fetchall()
        counts = {str(row["status"]): int(row["row_count"]) for row in rows}
        return counts.get("pending", 0), counts.get("dead_letter", 0)
