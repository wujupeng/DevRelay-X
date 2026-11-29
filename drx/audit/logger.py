"""Append-only audit logger."""

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from drx.models.audit import AuditRecord
from drx.storage.database import SessionLocal


class AuditLogger:
    """Append-only audit logger. No update/delete paths exist."""

    VALID_CATEGORIES = frozenset(
        {
            "iteration",
            "tool_call",
            "policy",
            "gate",
            "memory",
            "context",
            "runtime",
            "planner",
        }
    )

    def append(self, run_id: str, category: str, payload: dict) -> str:
        if category not in self.VALID_CATEGORIES:
            raise ValueError(f"unknown audit category: {category}")
        audit_id = uuid.uuid4().hex
        record = AuditRecord(
            audit_id=audit_id,
            run_id=run_id,
            category=category,
            payload_json=json.dumps(payload, ensure_ascii=True, default=str),
            timestamp=datetime.now(UTC),
        )
        with SessionLocal() as session:
            session.add(record)
            session.commit()
        return audit_id

    def append_with_session(self, session: Session, run_id: str, category: str, payload: dict) -> str:
        if category not in self.VALID_CATEGORIES:
            raise ValueError(f"unknown audit category: {category}")
        audit_id = uuid.uuid4().hex
        record = AuditRecord(
            audit_id=audit_id,
            run_id=run_id,
            category=category,
            payload_json=json.dumps(payload, ensure_ascii=True, default=str),
            timestamp=datetime.now(UTC),
        )
        session.add(record)
        return audit_id