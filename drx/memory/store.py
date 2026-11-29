"""Memory store with append-only persistence and similarity retrieval."""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from drx.audit.logger import AuditLogger
from drx.evidence.execution import redact_secrets
from drx.memory.signature import TaskSignature, similarity
from drx.models.memory import MemoryRecord
from drx.storage.database import SessionLocal


class MemoryStore:
    """SQLite-backed cross-run memory with similarity retrieval."""

    def __init__(
        self,
        audit_logger: AuditLogger | None = None,
        enabled: bool = False,
    ) -> None:
        self._audit = audit_logger or AuditLogger()
        self.enabled = enabled

    def retrieve(
        self,
        signature: TaskSignature,
        *,
        budget_chars: int = 4000,
        run_id: str = "",
    ) -> list[MemoryRecord]:
        if not self.enabled or signature.is_empty:
            return []
        try:
            with SessionLocal() as session:
                records = session.query(MemoryRecord).all()
        except Exception:
            return []
        scored: list[tuple[float, MemoryRecord]] = []
        for record in records:
            try:
                sig_data = json.loads(record.task_signature_json)
                other = TaskSignature(
                    keywords=frozenset(sig_data.get("keywords", [])),
                    objective_hash=sig_data.get("objective_hash", ""),
                    criteria_count=sig_data.get("criteria_count", 0),
                )
            except (json.JSONDecodeError, TypeError):
                continue
            score = similarity(signature, other)
            if score > 0:
                scored.append((score, record))
        scored.sort(key=lambda x: -x[0])
        selected: list[MemoryRecord] = []
        used = 0
        for _, record in scored:
            content_len = len(record.content_json)
            if used + content_len > budget_chars:
                break
            selected.append(record)
            used += content_len
        if run_id and selected:
            self._audit.append(
                run_id,
                "memory",
                {"action": "retrieve", "count": len(selected), "budget_chars": budget_chars},
            )
        return selected

    def write(
        self,
        source_run_id: str,
        signature: TaskSignature,
        kind: str,
        content: dict,
        reusable_condition: str = "",
        run_id: str = "",
    ) -> str:
        if not self.enabled:
            return ""
        memory_id = uuid.uuid4().hex
        safe_content = redact_secrets(json.dumps(content, ensure_ascii=True, default=str))
        record = MemoryRecord(
            memory_id=memory_id,
            source_run_id=source_run_id,
            task_signature_json=signature.to_json(),
            kind=kind,
            reusable_condition=reusable_condition,
            content_json=safe_content,
            created_at=datetime.now(UTC),
        )
        try:
            with SessionLocal() as session:
                session.add(record)
                session.commit()
        except Exception:
            return ""
        if run_id:
            self._audit.append(
                run_id,
                "memory",
                {"action": "write", "memory_id": memory_id, "kind": kind},
            )
        return memory_id