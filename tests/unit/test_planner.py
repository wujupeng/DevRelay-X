"""Unit tests for planner, dependency graph, and scheduler (T16~T18)."""

import json

import pytest

from drx.planner.graph import CyclicDependencyError, DependencyGraph
from drx.planner.planner import Planner
from drx.planner.scheduler import SubtaskScheduler
from drx.planner.types import DecompositionResult, SubtaskSpec


class TestDependencyGraph:
    def test_add_subtask_and_dependencies(self) -> None:
        graph = DependencyGraph()
        graph.add_subtask("A")
        graph.add_subtask("B", depends_on=("A",))
        assert set(graph.subtasks()) == {"A", "B"}
        assert graph.dependencies("B") == ("A",)

    def test_self_dependency_raises(self) -> None:
        graph = DependencyGraph()
        with pytest.raises(CyclicDependencyError, match="depend on itself"):
            graph.add_subtask("A", depends_on=("A",))

    def test_cycle_detection(self) -> None:
        graph = DependencyGraph()
        graph.add_subtask("A", depends_on=("B",))
        graph.add_subtask("B", depends_on=("A",))
        assert graph.validate_acyclic() is False

    def test_topological_sort_layers(self) -> None:
        graph = DependencyGraph()
        graph.add_subtask("A")
        graph.add_subtask("B", depends_on=("A",))
        graph.add_subtask("C", depends_on=("A",))
        graph.add_subtask("D", depends_on=("B", "C"))
        layers = graph.topological_sort()
        assert layers[0] == ["A"]
        assert set(layers[1]) == {"B", "C"}
        assert layers[2] == ["D"]

    def test_topological_sort_cycle_raises(self) -> None:
        graph = DependencyGraph()
        graph.add_subtask("A", depends_on=("B",))
        graph.add_subtask("B", depends_on=("A",))
        with pytest.raises(CyclicDependencyError):
            graph.topological_sort()

    def test_empty_subtask_id_raises(self) -> None:
        graph = DependencyGraph()
        with pytest.raises(ValueError, match="must not be empty"):
            graph.add_subtask("")


class TestPlanner:
    def test_not_decomposable_within_budget_degrades(self) -> None:
        planner = Planner()
        result = planner.decompose(
            "task-1", "do something", ("criterion",),
            decomposable=False,
            objective_chars=100,
            budget_chars=2000,
        )
        assert result.degraded is True
        assert len(result.subtasks) == 1
        assert result.subtasks[0].subtask_id == "task-1"

    def test_no_runtime_decomposition_degrades(self) -> None:
        planner = Planner()
        result = planner.decompose(
            "task-1", "do something", ("criterion",),
            decomposable=True,
            objective_chars=3000,
            budget_chars=2000,
            runtime_decomposition=None,
        )
        assert result.degraded is True
        assert len(result.subtasks) == 1

    def test_invalid_json_degrades(self) -> None:
        planner = Planner()
        result = planner.decompose(
            "task-1", "do something", ("criterion",),
            decomposable=True,
            objective_chars=3000,
            budget_chars=2000,
            runtime_decomposition="not json",
        )
        assert result.degraded is True

    def test_valid_decomposition_produes_subtasks(self) -> None:
        planner = Planner()
        spec = json.dumps({
            "subtasks": [
                {"id": "s1", "objective": "step 1", "acceptance_criteria": ["c1"]},
                {"id": "s2", "objective": "step 2", "acceptance_criteria": ["c2"],
                 "depends_on": ["s1"]},
            ]
        })
        result = planner.decompose(
            "task-1", "do something big", ("criterion",),
            decomposable=True,
            objective_chars=3000,
            budget_chars=2000,
            runtime_decomposition=spec,
        )
        assert result.degraded is False
        assert len(result.subtasks) == 2
        assert result.subtasks[1].depends_on == ("s1",)

    def test_cyclic_decomposition_raises(self) -> None:
        planner = Planner()
        spec = json.dumps({
            "subtasks": [
                {"id": "s1", "objective": "a", "depends_on": ["s2"]},
                {"id": "s2", "objective": "b", "depends_on": ["s1"]},
            ]
        })
        with pytest.raises(CyclicDependencyError):
            planner.decompose(
                "task-1", "do something", ("criterion",),
                decomposable=True,
                objective_chars=3000,
                budget_chars=2000,
                runtime_decomposition=spec,
            )


class TestSubtaskScheduler:
    def test_single_subtask_pass(self) -> None:
        scheduler = SubtaskScheduler(max_parallel=2)
        decomposition = DecompositionResult(
            subtasks=(SubtaskSpec("s1", "obj", ("c",)),)
        )
        result = scheduler.schedule(decomposition, lambda spec: True)
        assert result.task_passed is True
        assert len(result.outcomes) == 1

    def test_single_subtask_fail(self) -> None:
        scheduler = SubtaskScheduler(max_parallel=2)
        decomposition = DecompositionResult(
            subtasks=(SubtaskSpec("s1", "obj", ("c",)),)
        )
        result = scheduler.schedule(decomposition, lambda spec: False)
        assert result.task_passed is False

    def test_critical_fail_skips_dependents(self) -> None:
        scheduler = SubtaskScheduler(max_parallel=2)
        decomposition = DecompositionResult(
            subtasks=(
                SubtaskSpec("s1", "obj1", ("c",), is_critical=True),
                SubtaskSpec("s2", "obj2", ("c",), depends_on=("s1",), is_critical=True),
            )
        )

        def execute(spec: SubtaskSpec) -> bool:
            return spec.subtask_id != "s1"

        result = scheduler.schedule(decomposition, execute)
        assert result.task_passed is False
        s2_outcome = next(o for o in result.outcomes if o.subtask_id == "s2")
        assert s2_outcome.skipped is True

    def test_parallel_independent_subtasks(self) -> None:
        scheduler = SubtaskScheduler(max_parallel=4)
        decomposition = DecompositionResult(
            subtasks=(
                SubtaskSpec("s1", "obj1", ("c",)),
                SubtaskSpec("s2", "obj2", ("c",)),
                SubtaskSpec("s3", "obj3", ("c",)),
            )
        )
        result = scheduler.schedule(decomposition, lambda spec: True)
        assert result.task_passed is True
        assert len(result.outcomes) == 3

    def test_non_critical_fail_does_not_skip(self) -> None:
        scheduler = SubtaskScheduler(max_parallel=2)
        decomposition = DecompositionResult(
            subtasks=(
                SubtaskSpec("s1", "obj1", ("c",), is_critical=False),
                SubtaskSpec("s2", "obj2", ("c",), depends_on=("s1",), is_critical=True),
            )
        )

        def execute(spec: SubtaskSpec) -> bool:
            return spec.subtask_id != "s1"

        result = scheduler.schedule(decomposition, execute)
        s2_outcome = next(o for o in result.outcomes if o.subtask_id == "s2")
        assert s2_outcome.skipped is False