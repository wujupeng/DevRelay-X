"""Iteration loop controller with append-only persistence."""

import hashlib
import uuid
from datetime import UTC, datetime

from drx.agent.config import IterationConfig
from drx.audit.logger import AuditLogger
from drx.models.iteration import IterationRecord


MAX_HARD_ITERATION_LIMIT = 50


class IterationLoop:
    """Controls multi-iteration retry with append-only IterationRecord persistence."""

    def __init__(
        self,
        run_id: str,
        config: IterationConfig,
        audit_logger: AuditLogger | None = None,
    ) -> None:
        self.run_id = run_id
        self.enabled = config.enabled
        self.max_iterations = min(config.max_iterations, MAX_HARD_ITERATION_LIMIT)
        self.iteration_count = 0
        self._records: list[IterationRecord] = []
        self._audit = audit_logger or AuditLogger()

    def should_continue(self) -> bool:
        if not self.enabled:
            return False
        return self.iteration_count < self.max_iterations

    def increment(self) -> None:
        self.iteration_count += 1

    def record(
        self,
        prompt: str,
        tool_call_ids: tuple[str, ...] = (),
        test_result_ref: str = "",
        outcome: str = "pending",
        subtask_id: str | None = None,
    ) -> IterationRecord:
        import json

        prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        record = IterationRecord(
            iteration_id=uuid.uuid4().hex,
            run_id=self.run_id,
            subtask_id=subtask_id,
            iteration_index=self.iteration_count,
            prompt_hash=prompt_hash,
            tool_call_ids_json=json.dumps(list(tool_call_ids)),
            test_result_ref=test_result_ref,
            timestamp=datetime.now(UTC),
            outcome=outcome,
        )
        self._records.append(record)
        self._audit.append(
            self.run_id,
            "iteration",
            {
                "iteration_id": record.iteration_id,
                "iteration_index": self.iteration_count,
                "outcome": outcome,
                "prompt_hash": prompt_hash,
            },
        )
        return record

    @property
    def records(self) -> tuple[IterationRecord, ...]:
        return tuple(self._records)

    @property
    def exhausted(self) -> bool:
        return self.iteration_count >= self.max_iterations