"""Planner types."""

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class SubtaskSpec:
    subtask_id: str
    objective: str
    acceptance_criteria: tuple[str, ...]
    depends_on: tuple[str, ...] = ()
    is_critical: bool = True


@dataclass(frozen=True, slots=True)
class DecompositionResult:
    subtasks: tuple[SubtaskSpec, ...]
    dependency_graph_snapshot: dict[str, list[str]] = field(default_factory=dict)
    degraded: bool = False
    reason: str = ""