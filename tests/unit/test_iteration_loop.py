"""Unit tests for the multi-iteration loop (T07~T10)."""

import pytest

from drx.agent.config import IterationConfig
from drx.agent.feedback import FailureFeedbackBuilder
from drx.agent.iteration import MAX_HARD_ITERATION_LIMIT, IterationLoop
from drx.agent.run import AgentRun, AgentRunState


class TestIterationConfig:
    def test_defaults_disable_iteration(self) -> None:
        config = IterationConfig()
        assert config.enabled is False
        assert config.max_iterations == 10
        assert config.runtime_retry == 3

    def test_max_iterations_capped_at_hard_limit(self) -> None:
        config = IterationConfig(enabled=True, max_iterations=50)
        loop = IterationLoop("run-1", config)
        assert loop.max_iterations == min(50, MAX_HARD_ITERATION_LIMIT)


class TestIterationLoop:
    def test_disabled_loop_never_continues(self) -> None:
        loop = IterationLoop("run-1", IterationConfig(enabled=False))
        assert loop.should_continue() is False

    def test_enabled_loop_continues_until_limit(self) -> None:
        loop = IterationLoop("run-1", IterationConfig(enabled=True, max_iterations=3))
        assert loop.should_continue() is True
        loop.increment()
        assert loop.iteration_count == 1
        loop.increment()
        loop.increment()
        assert loop.exhausted is True
        assert loop.should_continue() is False

    def test_record_appends_and_returns_iteration_record(self) -> None:
        loop = IterationLoop("run-1", IterationConfig(enabled=True, max_iterations=5))
        loop.increment()
        record = loop.record("test prompt", outcome="fail")
        assert record.run_id == "run-1"
        assert record.iteration_index == 1
        assert record.outcome == "fail"
        assert len(record.prompt_hash) == 64
        assert len(loop.records) == 1

    def test_records_property_returns_immutable_tuple(self) -> None:
        loop = IterationLoop("run-1", IterationConfig(enabled=True))
        assert isinstance(loop.records, tuple)


class TestFailureFeedbackBuilder:
    def test_build_includes_iteration_and_failed_tests(self) -> None:
        builder = FailureFeedbackBuilder()
        feedback = builder.build(
            failed_tests_output="AssertionError: expected 5 got 3",
            current_diff="diff --git a/foo b/foo",
            iteration_index=2,
            test_command=("python", "-m", "pytest", "-q"),
            exit_code=1,
            stdout="assert 3 == 5",
            stderr="",
            current_code="def add(): return 3",
        )
        assert "<iteration>2</iteration>" in feedback
        assert "<test_command>python -m pytest -q</test_command>" in feedback
        assert "<exit_code>1</exit_code>" in feedback
        assert "assert 3 == 5" in feedback
        assert "def add(): return 3" in feedback
        assert "AssertionError" in feedback
        assert "previous_diff" in feedback

    def test_build_redacts_secrets(self) -> None:
        builder = FailureFeedbackBuilder()
        feedback = builder.build(
            failed_tests_output="password=sk-secret-abc123 failed",
            current_diff="",
            iteration_index=1,
        )
        assert "sk-secret-abc123" not in feedback
        assert "REDACTED" in feedback


class TestIteratingStateMachine:
    def test_test_fail_can_transition_to_iterating(self) -> None:
        run = AgentRun("run", "task", "agent", "runtime")
        run.transition(AgentRunState.PREPARING)
        run.transition(AgentRunState.RUNNING)
        run.transition(AgentRunState.CHANGED)
        run.transition(AgentRunState.TESTING)
        run.transition(AgentRunState.TEST_FAIL)
        run.transition(AgentRunState.ITERATING)
        assert run.state is AgentRunState.ITERATING

    def test_iterating_can_transition_to_running(self) -> None:
        run = AgentRun("run", "task", "agent", "runtime")
        for state in (
            AgentRunState.PREPARING,
            AgentRunState.RUNNING,
            AgentRunState.CHANGED,
            AgentRunState.TESTING,
            AgentRunState.TEST_FAIL,
            AgentRunState.ITERATING,
        ):
            run.transition(state)
        run.transition(AgentRunState.RUNNING)
        assert run.state is AgentRunState.RUNNING

    def test_full_iteration_cycle_reaches_test_pass(self) -> None:
        run = AgentRun("run", "task", "agent", "runtime")
        for state in (
            AgentRunState.PREPARING,
            AgentRunState.RUNNING,
            AgentRunState.CHANGED,
            AgentRunState.TESTING,
            AgentRunState.TEST_FAIL,
            AgentRunState.ITERATING,
            AgentRunState.RUNNING,
            AgentRunState.CHANGED,
            AgentRunState.TESTING,
            AgentRunState.TEST_PASS,
        ):
            run.transition(state)
        assert run.state is AgentRunState.TEST_PASS

    def test_test_pass_cannot_transition_to_iterating(self) -> None:
        run = AgentRun("run", "task", "agent", "runtime")
        for state in (
            AgentRunState.PREPARING,
            AgentRunState.RUNNING,
            AgentRunState.CHANGED,
            AgentRunState.TESTING,
            AgentRunState.TEST_PASS,
        ):
            run.transition(state)
        with pytest.raises(ValueError, match="illegal AgentRun transition"):
            run.transition(AgentRunState.ITERATING)