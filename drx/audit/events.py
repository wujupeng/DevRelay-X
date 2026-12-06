"""Append-only execution event logger.

Design invariants:
- Persist first (commit), then publish to in-process subscribers.
- Never silently drop an event on persistence failure (raise EventPersistenceError).
- Idempotent by ``event_id`` (duplicate replay returns the existing row, no re-insert).
- ``seq`` comes from SQLite AUTOINCREMENT; concurrent writers get unique sequences.
- ``payload`` is redacted before storage (no tokens/keys/passwords).
- The digest chain detects record changes; it is NOT a tamper-proof store and the
  API never mutates/deletes events.
"""

import hashlib
import json
import threading
import uuid
from datetime import UTC, datetime
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from drx.evidence.execution import redact_metadata
from drx.models.event import EventRecord

VALID_SOURCES = frozenset(
    {"AI_GENERATED", "AI_ASSISTED", "HUMAN", "AUTOMATED_SCRIPT", "UNKNOWN"}
)


class EventPersistenceError(RuntimeError):
    """Raised when an event cannot be persisted (must not be silently lost)."""


def _digest(value: dict[str, Any]) -> str:
    blob = json.dumps(
        value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return redact_metadata(value)
    return value


class EventLogger:
    """Thread-safe append-only event log with persist-then-publish semantics."""

    def __init__(self, session_factory: Callable[[], Any] | None = None) -> None:
        self._session_factory = session_factory
        self._lock = threading.Lock()
        self._condition = threading.Condition()
        self._cache: dict[str, list[dict[str, Any]]] = {}

    def _factory(self) -> Callable[[], Any]:
        if self._session_factory is not None:
            return self._session_factory
        from drx.storage.database import SessionLocal  # local import avoids cycle
        return SessionLocal

    def append(
        self,
        *,
        event_type: str,
        source: str = "UNKNOWN",
        task_id: str | None = None,
        run_id: str | None = None,
        action_id: str | None = None,
        payload: dict[str, Any] | None = None,
        event_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> dict[str, Any]:
        if source not in VALID_SOURCES:
            source = "UNKNOWN"
        occurred_at = occurred_at or datetime.now(UTC)
        safe_payload = _redact(payload or {})
        factory = self._factory()
        with self._lock:
            session = factory()
            try:
                if event_id is not None:
                    existing = session.execute(
                        select(EventRecord).where(EventRecord.event_id == event_id)
                    ).scalars().first()
                    if existing is not None:
                        return self._to_dict(existing)
                previous = session.execute(
                    select(EventRecord).order_by(EventRecord.seq.desc()).limit(1)
                ).scalars().first()
                previous_digest = previous.event_digest if previous is not None else ""
                new_event_id = event_id or uuid.uuid4().hex
                record = EventRecord(
                    event_id=new_event_id,
                    task_id=task_id,
                    run_id=run_id,
                    action_id=action_id,
                    event_type=event_type,
                    source=source,
                    payload_json=json.dumps(safe_payload, ensure_ascii=True, default=str),
                    occurred_at=occurred_at,
                    recorded_at=datetime.now(UTC),
                    previous_digest=previous_digest,
                    event_digest=_digest(
                        {
                            "event_id": new_event_id,
                            "task_id": task_id,
                            "run_id": run_id,
                            "action_id": action_id,
                            "event_type": event_type,
                            "source": source,
                            "payload": safe_payload,
                            "occurred_at": occurred_at.isoformat(),
                            "previous_digest": previous_digest,
                        }
                    ),
                )
                session.add(record)
                session.commit()
                result = self._to_dict(record)
            except IntegrityError as error:
                session.rollback()
                raise EventPersistenceError(
                    f"duplicate event rejected: {error}"
                ) from error
            except SQLAlchemyError as error:
                session.rollback()
                raise EventPersistenceError(
                    f"event persistence failed: {error}"
                ) from error
            finally:
                session.close()
        # Publish ONLY after a successful commit.
        with self._condition:
            self._cache.setdefault(run_id or "", []).append(result)
            self._condition.notify_all()
        return result

    @staticmethod
    def _to_dict(record: EventRecord) -> dict[str, Any]:
        try:
            payload = json.loads(record.payload_json or "{}")
        except ValueError:
            payload = {}
        return {
            "event_id": record.event_id,
            "seq": record.seq,
            "task_id": record.task_id,
            "run_id": record.run_id,
            "action_id": record.action_id,
            "event_type": record.event_type,
            "source": record.source,
            "payload": payload,
            "occurred_at": record.occurred_at.isoformat() if record.occurred_at else None,
            "recorded_at": record.recorded_at.isoformat() if record.recorded_at else None,
            "previous_digest": record.previous_digest,
            "event_digest": record.event_digest,
        }

    def wait_after(
        self, run_id: str, after_seq: int, timeout: float = 1.0
    ) -> list[dict[str, Any]]:
        with self._condition:
            self._condition.wait(timeout=timeout)
        return [e for e in self._cache.get(run_id or "", []) if e["seq"] > after_seq]