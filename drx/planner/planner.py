"""Planner: decompose large tasks into subtasks with dependencies."""

import json
import uuid

from drx.audit.logger import AuditLogger
from drx.planner.graph import CyclicDependencyError, DependencyGraph
from drx.planner.types import DecompositionResult, SubtaskSpec


class Planner:
    """Decompose a task into subtasks using the runtime when over budget."""

    def __init__(self, audit_logger: AuditLogger | None = None) -> None:
        self._audit = audit_logger or AuditLogger()

    def decompose(
        self,
        task_id: str,
        objective: str,
        acceptance_criteria: tuple[str, ...],
        *,
        decomposable: bool,
        objective_chars: int,
        budget_chars: int = 2000,
        runtime_decomposition: str | None = None,
        run_id: str = "",
    ) -> DecompositionResult:
        over_budget = objective_chars > budget_chars
        if not decomposable and not over_budget:
            return DecompositionResult(
                subtasks=(
                    SubtaskSpec(
                        subtask_id=task_id,
                        objective=objective,
                        acceptance_criteria=acceptance_criteria,
                    ),
                ),
                degraded=True,
                reason="task not decomposable and within budget",
            )
        if runtime_decomposition is None:
            return DecompositionResult(
                subtasks=(
                    SubtaskSpec(
                        subtask_id=task_id,
                        objective=objective,
                        acceptance_criteria=acceptance_criteria,
                    ),
                ),
                degraded=True,
                reason="runtime decomposition unavailable; single subtask",
            )
        try:
            spec = json.loads(runtime_decomposition)
        except (json.JSONDecodeError, TypeError):
            return DecompositionResult(
                subtasks=(
                    SubtaskSpec(
                        subtask_id=task_id,
                        objective=objective,
                        acceptance_criteria=acceptance_criteria,
                    ),
                ),
                degraded=True,
                reason="runtime returned invalid decomposition JSON",
            )
        subtasks, graph_snapshot = self._build_subtasks(task_id, spec)
        if run_id:
            self._audit.append(
                run_id,
                "planner",
                {
                    "task_id": task_id,
                    "subtask_count": len(subtasks),
                    "degraded": False,
                    "graph": graph_snapshot,
                },
            )
        return DecompositionResult(subtasks=tuple(subtasks), dependency_graph_snapshot=graph_snapshot)

    def _build_subtasks(
        self, task_id: str, spec: dict
    ) -> tuple[list[SubtaskSpec], dict[str, list[str]]]:
        raw_subtasks = spec.get("subtasks", [])
        if not isinstance(raw_subtasks, list) or not raw_subtasks:
            raise ValueError("decomposition spec missing subtasks list")
        graph = DependencyGraph()
        subtasks: list[SubtaskSpec] = []
        for raw in raw_subtasks:
            if not isinstance(raw, dict):
                continue
            subtask_id = raw.get("id") or f"{task_id}-{uuid.uuid4().hex[:8]}"
            depends_on = tuple(raw.get("depends_on", []) or [])
            graph.add_subtask(subtask_id, depends_on)
            subtasks.append(
                SubtaskSpec(
                    subtask_id=subtask_id,
                    objective=raw.get("objective", ""),
                    acceptance_criteria=tuple(raw.get("acceptance_criteria", []) or []),
                    depends_on=depends_on,
                    is_critical=bool(raw.get("is_critical", True)),
                )
            )
        if not graph.validate_acyclic():
            raise CyclicDependencyError("decomposition contains a dependency cycle")
        snapshot = {
            subtask.subtask_id: list(subtask.depends_on) for subtask in subtasks
        }
        return subtasks, snapshot