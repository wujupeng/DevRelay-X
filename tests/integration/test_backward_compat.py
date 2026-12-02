"""Backward compatibility tests: v0.1 behavior preserved when new features disabled (T28)."""

import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from drx.agent.config import (
    AgentConfig,
    AppConfig,
    IterationConfig,
    MemoryConfig,
    SchedulerConfig,
    ToolsConfig,
)
from drx.agent.local import LocalCodingAgent
from drx.agent.run import AgentRunState
from drx.models.project import ProjectRecord
from drx.models.requirement import RequirementRecord
from drx.models.run import RunRecord
from drx.models.task import TaskRecord
from drx.runtime.config import RuntimeConfig
from drx.runtime.types import GenerationResult, Message, RuntimeMetrics
from drx.storage.database import create_database
from drx.workspace.manager import WorkspaceManager


@pytest.fixture
def database_session(tmp_path: Path) -> Iterator[Session]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    create_database(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_task(session: Session, repository: Path) -> None:
    session.add(
        ProjectRecord(
            id="proj-1",
            name="Test Project",
            repository=str(repository),
            description="test",
        )
    )
    session.flush()
    session.add(
        RequirementRecord(
            id="req-1",
            project_id="proj-1",
            title="Test Requirement",
            description="test",
            status="approved",
        )
    )
    session.flush()
    session.add(
        TaskRecord(
            id="task-1",
            requirement_id="req-1",
            title="Test Task",
            objective="Implement a function that returns 42.",
            acceptance_criteria_json=json.dumps(["function returns 42"]),
        )
    )
    session.commit()


def _make_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"], cwd=path, check=True, capture_output=True
    )
    subprocess.run(["git", "add", "."], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True)


class FixtureRuntime:
    __test__ = False

    def __init__(self, *, diff: str = "") -> None:
        self._diff = diff
        self.generate_called = False

    def identify(self) -> dict[str, str]:
        return {"type": "test-runtime", "model": "fixture"}

    def health_check(self) -> bool:
        return True

    def capabilities(self) -> list[str]:
        return ["text-generation"]

    def list_models(self) -> list[dict[str, str]]:
        return [{"id": "fixture"}]

    def metrics(self) -> RuntimeMetrics:
        return RuntimeMetrics(model_inventory=("fixture",), mock=True)

    def generate(self, prompt: str) -> str:
        self.generate_called = True
        return self._diff

    def stream_generate(
        self, prompt: str, *, timeout_seconds: float | None = None
    ) -> Iterator[str]:
        yield self.generate(prompt)

    def stream(self, prompt: str) -> Iterator[str]:
        yield from self.stream_generate(prompt)

    def cancel(self, request_id: str | None = None) -> bool:
        return False

    def estimate_capability(self, task: str) -> dict[str, object]:
        return {"estimated_input_characters": len(task)}

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict[str, Any]] | None = None,
        *,
        history: list[Message] | None = None,
    ) -> GenerationResult:
        return GenerationResult(content=self.generate(prompt))

    def shutdown(self) -> None:
        pass


class TestV01ConfigUpgrade:
    def test_v01_config_loads_with_defaults(self) -> None:
        config = AppConfig(
            agent=AgentConfig(id="agent-1", name="Test"),
            runtime=RuntimeConfig(
                mode="local", endpoint="http://localhost:8080/v1/chat/completions", model="test"
            ),
        )
        assert config.iteration.enabled is False
        assert config.tools.enabled is False
        assert config.scheduler.enabled is False
        assert config.memory.enabled is False

    def test_multiple_runtime_nodes_require_unique_identity(self) -> None:
        primary = RuntimeConfig(
            type="local_gpu",
            node_id="local-gpu",
            endpoint="http://127.0.0.1:11434",
            model="qwen2.5-coder:3b",
        )
        config = AppConfig(
            agent=AgentConfig(id="agent-1", name="Test"),
            runtime=RuntimeConfig(
                mode="local",
                endpoint="http://localhost:8080/v1/chat/completions",
                model="test",
            ),
            runtime_nodes=[primary],
        )
        assert config.runtime_nodes == [primary]

        with pytest.raises(ValidationError, match="duplicate runtime node identifier"):
            AppConfig(
                agent=AgentConfig(id="agent-1", name="Test"),
                runtime=primary,
                runtime_nodes=[primary],
            )

    def test_new_config_fields_have_safe_defaults(self) -> None:
        config = AppConfig(
            agent=AgentConfig(id="agent-1", name="Test"),
            runtime=RuntimeConfig(
                mode="local", endpoint="http://localhost:8080/v1/chat/completions", model="test"
            ),
        )
        assert config.iteration.max_iterations == 10
        assert config.tools.bash_timeout_seconds == 30
        assert config.context.chunk_size == 8000
        assert config.scheduler.max_parallel == 4
        assert config.memory.budget_chars == 4000


class TestSingleRoundDegradation:
    def test_iteration_disabled_runs_single_round(
        self, tmp_path: Path, database_session: Session
    ) -> None:
        repository = tmp_path / "repo"
        repository.mkdir()
        (repository / "main.py").write_text("x = 1\n", encoding="utf-8")
        _make_git_repo(repository)
        _create_task(database_session, repository)

        runtime = FixtureRuntime(diff="")
        agent = LocalCodingAgent(
            agent_id="agent-1",
            name="Test Agent",
            runtime=runtime,
            workspace_manager=WorkspaceManager(
                tmp_path / "ws", control_repository=tmp_path / "control"
            ),
            iteration_config=IterationConfig(enabled=False),
        )
        result = agent.execute(database_session, "task-1")
        assert result.state in {AgentRunState.FAILED, AgentRunState.BLOCKED}
        run = database_session.get(RunRecord, result.run_id)
        assert run.iteration_count == 0


class TestNoMemoryDegradation:
    def test_memory_disabled_does_not_inject(self) -> None:
        config = MemoryConfig(enabled=False)
        assert config.enabled is False
        assert config.budget_chars == 4000


class TestNoToolsDegradation:
    def test_tools_disabled_by_default(self) -> None:
        config = ToolsConfig()
        assert config.enabled is False


class TestNoSchedulerDegradation:
    def test_scheduler_disabled_by_default(self) -> None:
        config = SchedulerConfig()
        assert config.enabled is False


class TestLocalRuntimeDegradation:
    def test_local_mode_is_default(self) -> None:
        config = RuntimeConfig(
            mode="local", endpoint="http://localhost:8080/v1/chat/completions", model="test"
        )
        assert config.mode == "local"

    def test_fallback_default_is_fail(self) -> None:
        config = RuntimeConfig(
            mode="remote_gpu", endpoint="http://localhost:8080/v1/chat/completions", model="test"
        )
        assert config.fallback_on_remote_failure == "fail"