"""Subtask scheduler with dependency-aware parallel execution."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from drx.planner.graph import DependencyGraph
from drx.planner.types import DecompositionResult, SubtaskSpec


@dataclass(frozen=True, slots=True)
class SubtaskOutcome:
    subtask_id: str
    success: bool
    skipped: bool = False
    failure_reason: str = ""


@dataclass(frozen=True, slots=True)
class TaskResult:
    task_passed: bool
    outcomes: tuple[SubtaskOutcome, ...]
    failure_reason: str = ""


class SubtaskScheduler:
    """Schedule subtasks respecting dependencies, with parallel layers."""

    def __init__(self, max_parallel: int = 4) -> None:
        self.max_parallel = max(1, min(max_parallel, 16))

    def schedule(
        self,
        decomposition: DecompositionResult,
        execute_subtask: Callable[[SubtaskSpec], bool],
    ) -> TaskResult:
        graph = DependencyGraph()
        for subtask in decomposition.subtasks:
            graph.add_subtask(subtask.subtask_id, subtask.depends_on)
        layers = graph.topological_sort()
        outcomes: dict[str, SubtaskOutcome] = {}
        failed_critical = False
        failure_reason = ""
        for layer in layers:
            if failed_critical:
                for subtask_id in layer:
                    outcomes[subtask_id] = SubtaskOutcome(
                        subtask_id=subtask_id, success=False, skipped=True
                    )
                continue
            runnable = [
                spec
                for subtask_id in layer
                for spec in decomposition.subtasks
                if spec.subtask_id == subtask_id
            ]
            if len(runnable) <= 1:
                for spec in runnable:
                    success = execute_subtask(spec)
                    outcomes[spec.subtask_id] = SubtaskOutcome(
                        subtask_id=spec.subtask_id, success=success
                    )
                    if not success and spec.is_critical:
                        failed_critical = True
                        failure_reason = f"critical subtask failed: {spec.subtask_id}"
            else:
                with ThreadPoolExecutor(max_workers=self.max_parallel) as pool:
                    future_map = {
                        pool.submit(execute_subtask, spec): spec for spec in runnable
                    }
                    for future in as_completed(future_map):
                        spec = future_map[future]
                        try:
                            success = future.result()
                        except Exception:
                            success = False
                        outcomes[spec.subtask_id] = SubtaskOutcome(
                            subtask_id=spec.subtask_id, success=success
                        )
                        if not success and spec.is_critical:
                            failed_critical = True
                            failure_reason = f"critical subtask failed: {spec.subtask_id}"
        all_passed = all(
            outcomes[spec.subtask_id].success for spec in decomposition.subtasks
        )
        return TaskResult(
            task_passed=all_passed and not failed_critical,
            outcomes=tuple(outcomes[spec.subtask_id] for spec in decomposition.subtasks),
            failure_reason=failure_reason,
        )