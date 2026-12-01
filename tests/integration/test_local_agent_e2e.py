import difflib
import json
import secrets
import shutil
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from drx.agent.config import TestConfig
from drx.agent.local import LocalCodingAgent
from drx.agent.run import AgentRunState
from drx.evidence.test import TestEvidence
from drx.git.service import GitService
from drx.models.evidence import EvidenceRecord
from drx.models.project import ProjectRecord
from drx.models.requirement import RequirementRecord
from drx.models.run import RunRecord
from drx.models.task import TaskRecord
from drx.policy.engine import PolicyEngine
from drx.runtime.config import RuntimeConfig
from drx.runtime.factory import RuntimeFactory
from drx.runtime.scheduler import RuntimeRequirements, RuntimeScheduler
from drx.runtime.types import GenerationResult, Message, RuntimeMetrics
from drx.storage.database import create_database
from drx.workspace.manager import WorkspaceManager


class FixtureRuntime:
    __test__ = False

    def __init__(
        self,
        *,
        available: bool = True,
        node_id: str = "fixture-node",
        latency_ms: float = 1,
    ) -> None:
        self.available = available
        self.node_id = node_id
        self.latency_ms = latency_ms
        self.closed = False
        self.generate_called = False

    def identify(self) -> dict[str, str]:
        return {
            "type": "test-runtime",
            "node_id": self.node_id,
            "endpoint": "http://127.0.0.1:8080",
            "model": "deterministic-fixture",
            "mock": True,
            "backend": "fixture",
        }

    def capabilities(self) -> list[str]:
        return ["text-generation"]

    def health_check(self) -> bool:
        return self.available

    def list_models(self) -> list[dict[str, str]]:
        return [{"id": "deterministic-fixture"}]

    def metrics(self) -> RuntimeMetrics:
        return RuntimeMetrics(
            latency_ms=self.latency_ms,
            model_inventory=("deterministic-fixture",),
            capabilities=("text-generation",),
            mock=True,
            inference_backend="fixture",
            source="test-fixture",
        )

    def generate(self, prompt: str) -> str:
        self.generate_called = True
        assert "Do not declare or imply Gate PASS" in prompt
        workspace_path = prompt.split("Allowed workspace: ", maxsplit=1)[1].splitlines()[0]
        source_path = Path(workspace_path) / "calculator.py"
        old_source = source_path.read_text(encoding="utf-8")
        new_source = old_source.replace("return None", "return left + right", 1)
        new_source = new_source.replace("return None", "return left - right", 1)
        diff = difflib.unified_diff(
            old_source.splitlines(keepends=True),
            new_source.splitlines(keepends=True),
            fromfile="a/calculator.py",
            tofile="b/calculator.py",
        )
        return "diff --git a/calculator.py b/calculator.py\n" + "".join(diff)

    def stream(self, prompt: str) -> Iterator[str]:
        yield self.generate(prompt)

    def stream_generate(
        self, prompt: str, *, timeout_seconds: float | None = None
    ) -> Iterator[str]:
        yield from self.stream(prompt)

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict[str, Any]] | None = None,
        *,
        history: list[Message] | None = None,
    ) -> GenerationResult:
        return GenerationResult(content=self.generate(prompt))

    def cancel(self, request_id: str | None = None) -> bool:
        return False

    def estimate_capability(self, task: str) -> dict[str, object]:
        return {"fixture": True, "task_length": len(task)}

    def shutdown(self) -> None:
        self.closed = True


class FailingFixtureRuntime(FixtureRuntime):
    def generate(self, prompt: str) -> str:
        return super().generate(prompt).replace(
            "+    return left + right", "+    return 0"
        )


class CrashingFixtureRuntime(FixtureRuntime):
    def generate(self, prompt: str) -> str:
        raise RuntimeError("simulated model generation failure")


def _allow_high_risk_actions() -> PolicyEngine:
    return PolicyEngine(
        allowed_actions=(
            PolicyEngine.DEFAULT_ALLOWED_ACTIONS | PolicyEngine.HIGH_RISK_ACTIONS
        )
    )


def test_policy_denial_prevents_runtime_generation(
    tmp_path: Path, database_session: Session
) -> None:
    repository = tmp_path / "calculator"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "calculator", repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)
    runtime = FixtureRuntime()
    policy = PolicyEngine(
        allowed_actions=PolicyEngine.DEFAULT_ALLOWED_ACTIONS - {"runtime.generate"}
    )
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=runtime,
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
        policy_engine=policy,
    )

    result = agent.execute(database_session, "calculator-task")

    assert result.state is AgentRunState.BLOCKED
    assert result.gate_decision == "blocked"
    assert "policy denied action 'runtime.generate'" in result.evidence["failure_reason"]
    assert not runtime.generate_called
    assert database_session.get(TaskRecord, "calculator-task").status == "blocked"


def test_database_rejects_task_state_transition_bypass(
    tmp_path: Path, database_session: Session
) -> None:
    _create_task(database_session, tmp_path / "calculator")

    with pytest.raises(IntegrityError, match="illegal or unverified Task status transition"):
        database_session.execute(
            text("UPDATE tasks SET status = 'pass' WHERE id = 'calculator-task'")
        )
    database_session.rollback()

    with pytest.raises(IntegrityError, match="illegal or unverified Task status transition"):
        database_session.execute(
            text("UPDATE tasks SET status = 'implemented' WHERE id = 'calculator-task'")
        )
    database_session.rollback()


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
            id="calculator-project",
            name="Calculator",
            repository=str(repository),
            description="E2E fixture project",
        )
    )
    session.flush()
    session.add(
        RequirementRecord(
            id="calculator-requirement",
            project_id="calculator-project",
            title="Calculator functions",
            description="Implement arithmetic",
            status="approved",
        )
    )
    session.flush()
    session.add(
        TaskRecord(
            id="calculator-task",
            requirement_id="calculator-requirement",
            title="Implement calculator functions",
            objective="Implement missing add and subtract functions.",
            acceptance_criteria_json=json.dumps(
                ["add returns the sum", "subtract returns the difference"]
            ),
        )
    )
    session.commit()


def _make_git_repository(path: Path) -> None:
    subprocess.run(
        ["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True
    )
    subprocess.run(["git", "config", "user.name", "DevRelay E2E"], cwd=path, check=True)
    subprocess.run(
        ["git", "config", "user.email", "devrelay-e2e@example.invalid"],
        cwd=path,
        check=True,
    )
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(
        ["git", "commit", "-m", "calculator fixture"],
        cwd=path,
        check=True,
        capture_output=True,
    )


def test_task_to_agent_run_evidence_and_gate(tmp_path: Path, database_session: Session) -> None:
    repository = tmp_path / "calculator"
    fixture_source = Path(__file__).parents[1] / "fixtures" / "calculator"
    shutil.copytree(fixture_source, repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)

    runtime = FixtureRuntime()
    scheduler = RuntimeScheduler([runtime])
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=scheduler,
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
        test_config=TestConfig(framework="pytest"),
        policy_engine=_allow_high_risk_actions(),
        runtime_requirements=RuntimeRequirements(allow_mock=True),
    )
    result = agent.execute(database_session, "calculator-task")

    assert result.state is AgentRunState.COMPLETED, result.evidence["failure_reason"]
    assert result.gate_decision == "pass"
    assert result.evidence["state_transitions"] == [
        "created",
        "preparing",
        "running",
        "changed",
        "testing",
        "test_pass",
        "evidence_collected",
        "gate_pending",
        "completed",
    ]
    assert result.evidence["changed_files"] == ["calculator.py"]
    assert result.evidence["commit_created"] is True
    assert result.evidence["final_commit"] != result.evidence["initial_commit"]
    assert result.evidence["test_exit_code"] == 0
    assert "2 passed" in result.evidence["test_output"]
    assert "+    return left + right" in result.evidence["diff"]
    assert all(gate["status"] == "pass" for gate in result.evidence["gate_results"])
    assert result.evidence["runtime_metadata"]["mock"] is True
    assert (
        result.evidence["runtime_metadata"]["runtime_selection"]["metrics"]["mock"]
        is True
    )
    agent.stop()


def test_agent_reselects_runtime_after_explicit_generation_failure(
    tmp_path: Path,
    database_session: Session,
) -> None:
    repository = tmp_path / "calculator"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "calculator", repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)
    scheduler = RuntimeScheduler(
        [
            CrashingFixtureRuntime(node_id="z-failing", latency_ms=1),
            FixtureRuntime(node_id="a-working", latency_ms=100),
        ]
    )
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=scheduler,
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
        test_config=TestConfig(framework="pytest"),
        policy_engine=_allow_high_risk_actions(),
        runtime_requirements=RuntimeRequirements(allow_mock=True),
    )

    result = agent.execute(database_session, "calculator-task")

    assert result.gate_decision == "pass"
    attempts = result.evidence["runtime_metadata"]["runtime_attempts"]
    assert [attempt["node_id"] for attempt in attempts] == [
        "z-failing",
        "a-working",
    ]
    assert attempts[0]["status"] == "error"
    assert attempts[1]["status"] == "completed"
    assert result.evidence["runtime_metadata"]["node_id"] == "a-working"
    assert all(gate["status"] == "pass" for gate in result.evidence["gate_results"])
    agent.stop()

    task = database_session.get(TaskRecord, "calculator-task")
    run = database_session.get(RunRecord, result.run_id)
    evidence = database_session.scalars(
        select(EvidenceRecord).where(EvidenceRecord.run_id == result.run_id)
    ).one()
    assert task is not None and task.status == "pass"
    assert run is not None and run.status == "completed"
    assert run.final_commit == result.evidence["final_commit"]
    assert evidence.result == "pass"
    assert agent.collect_evidence(database_session, result) == result.evidence


@pytest.mark.parametrize(
    ("model", "mock", "backend"),
    [
        ("mock-only-v1", True, "mock"),
        ("qwen2.5-coder:3b", False, "ollama"),
    ],
)
def test_remote_runtime_agent_run_preserves_backend_truth_and_all_gates(
    tmp_path: Path,
    database_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    mock: bool,
    backend: str,
) -> None:
    repository = tmp_path / "calculator"
    fixture_source = Path(__file__).parents[1] / "fixtures" / "calculator"
    shutil.copytree(fixture_source, repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)

    ca_bundle = tmp_path / "test-ca.pem"
    ca_bundle.write_text("test-only CA placeholder", encoding="utf-8")
    monkeypatch.setenv("DRX_REMOTE_GPU_TOKEN", secrets.token_urlsafe(32))
    expected_config = RuntimeConfig(
        type="remote_gpu",
        endpoint="https://192.168.2.2:8765",
        model=model,
        ca_bundle_file=ca_bundle,
        token_env_var="DRX_REMOTE_GPU_TOKEN",
    )
    request_ids: list[str] = []
    pending_jobs: dict[str, dict[str, Any]] = {}

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "192.168.2.2"
        assert request.url.port == 8765
        if request.url.path == "/api/v1/health":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "node_id": "Node-002",
                    "mock": mock,
                    "inference_backend": backend,
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/inference":
            payload = json.loads(request.content)
            request_id = payload["request_id"]
            job_id = str(uuid4())
            request_ids.append(request_id)
            pending_jobs[job_id] = {
                "request_id": request_id,
                "model": model,
                "mock": mock,
                "backend": backend,
                "response": FixtureRuntime().generate(payload["prompt"]),
            }
            return httpx.Response(
                202,
                json={
                    "request_id": request_id,
                    "job_id": job_id,
                    "status": "QUEUED",
                    "model": model,
                    "response": None,
                    "usage": None,
                    "metrics": {"duration_ms": None},
                    "mock": mock,
                    "inference_backend": backend,
                    "error_code": None,
                },
            )
        if request.method == "GET" and request.url.path.startswith("/api/v1/jobs/"):
            job_id = request.url.path.split("/")[4]
            job = pending_jobs[job_id]
            completed_at = datetime.now(UTC).isoformat()
            payload = {
                "request_id": job["request_id"],
                "job_id": job_id,
                "status": "COMPLETED",
                "model": job["model"],
                "response": job["response"],
                "usage": None,
                "metrics": {"duration_ms": 1},
                "mock": job["mock"],
                "inference_backend": job["backend"],
                "error_code": None,
                "started_at": completed_at,
                "completed_at": completed_at,
            }
            body = (
                "event: token\n"
                f"data: {json.dumps({'text': job['response']})}\n\n"
                "event: complete\n"
                f"data: {json.dumps(payload)}\n\n"
            )
            return httpx.Response(
                200,
                content=body,
                headers={"content-type": "text/event-stream"},
            )
        raise AssertionError(f"unexpected contract path: {request.method} {request.url.path}")

    real_client = httpx.Client

    def isolated_client(**kwargs: object) -> httpx.Client:
        assert kwargs["verify"] == str(ca_bundle)
        assert kwargs["trust_env"] is False
        return real_client(
            transport=httpx.MockTransport(respond),
            timeout=kwargs["timeout"],
            trust_env=False,
        )

    monkeypatch.setattr("drx.runtime.remote_gpu.httpx.Client", isolated_client)
    runtime = RuntimeFactory.create(expected_config, audit_logger=Mock())
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=runtime,
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
        test_config=TestConfig(framework="pytest"),
        policy_engine=_allow_high_risk_actions(),
    )
    try:
        result = agent.execute(database_session, "calculator-task")
    finally:
        agent.stop()

    assert result.state is AgentRunState.COMPLETED, result.evidence["failure_reason"]
    assert result.gate_decision == "pass"
    assert request_ids
    metadata = result.evidence["runtime_metadata"]
    assert metadata["runtime_type"] == "remote_gpu"
    assert metadata["node_id"] == "Node-002"
    assert metadata["endpoint"] == "https://192.168.2.2:8765"
    assert metadata["model"] == model
    assert metadata["request_id"] == request_ids[0]
    assert metadata["transport"] == "https"
    assert metadata["stream"] == "sse"
    assert metadata["mock"] is mock
    assert metadata["inference_backend"] == backend
    assert all(gate["status"] == "pass" for gate in result.evidence["gate_results"])


def test_runtime_unavailable_is_persisted_as_blocked(
    tmp_path: Path, database_session: Session
) -> None:
    repository = tmp_path / "calculator"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "calculator", repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=FixtureRuntime(available=False),
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
    )

    result = agent.execute(database_session, "calculator-task")

    assert result.state is AgentRunState.BLOCKED
    assert result.gate_decision == "blocked"
    assert result.evidence["failure_reason"] == "configured model runtime is unavailable"
    assert result.evidence["gate_results"][0]["id"] == "G0_ENVIRONMENT"
    assert database_session.get(RunRecord, result.run_id).status == "blocked"


def test_real_test_failure_fails_gate_and_task(
    tmp_path: Path, database_session: Session
) -> None:
    repository = tmp_path / "calculator"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "calculator", repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=FailingFixtureRuntime(),
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
        test_config=TestConfig(framework="pytest"),
        policy_engine=_allow_high_risk_actions(),
    )

    result = agent.execute(database_session, "calculator-task")

    assert result.state is AgentRunState.FAILED
    assert result.gate_decision == "fail"
    assert result.evidence["test_exit_code"] != 0
    assert next(gate for gate in result.evidence["gate_results"] if gate["id"] == "G4_TEST")[
        "status"
    ] == "fail"
    assert database_session.get(TaskRecord, "calculator-task").status == "fail"


def test_workspace_changes_during_tests_block_commit(
    tmp_path: Path,
    database_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "calculator"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "calculator", repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=FixtureRuntime(),
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
        test_config=TestConfig(framework="pytest"),
        policy_engine=_allow_high_risk_actions(),
    )
    run_tests = agent.test_runner.run

    def mutate_workspace_after_tests(workspace: Path) -> TestEvidence:
        result = run_tests(workspace)
        (workspace / "test-side-effect.py").write_text("changed after tests\n")
        return result

    monkeypatch.setattr(agent.test_runner, "run", mutate_workspace_after_tests)
    result = agent.execute(database_session, "calculator-task")

    assert result.state is AgentRunState.FAILED
    assert result.gate_decision == "blocked"
    assert result.evidence["test_exit_code"] == 0
    assert result.evidence["commit_created"] is False
    assert "workspace changed during test execution" in result.evidence["failure_reason"]
    assert "test-side-effect.py" in result.evidence["changed_files"]
    assert database_session.get(TaskRecord, "calculator-task").status == "blocked"


def test_runtime_generation_error_is_persisted_as_failed(
    tmp_path: Path, database_session: Session
) -> None:
    repository = tmp_path / "calculator"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "calculator", repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=CrashingFixtureRuntime(),
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
        policy_engine=_allow_high_risk_actions(),
    )

    result = agent.execute(database_session, "calculator-task")

    assert result.state is AgentRunState.FAILED
    assert result.gate_decision == "blocked"
    assert result.evidence["failure_reason"] == "model runtime failed during generation"
    assert database_session.get(TaskRecord, "calculator-task").status == "blocked"
    assert database_session.get(RunRecord, result.run_id).status == "failed"


def test_git_commit_error_fails_gate_and_task(
    tmp_path: Path,
    database_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "calculator"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "calculator", repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)

    def fail_commit(_service: GitService, _message: str) -> str:
        raise RuntimeError("simulated Git commit failure")

    monkeypatch.setattr(GitService, "commit", fail_commit)
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=FixtureRuntime(),
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
        test_config=TestConfig(framework="pytest"),
        policy_engine=_allow_high_risk_actions(),
    )

    result = agent.execute(database_session, "calculator-task")

    assert result.state is AgentRunState.FAILED
    assert result.gate_decision == "fail"
    assert result.evidence["commit_created"] is False
    assert "local workspace commit failed" in result.evidence["failure_reason"]
    assert next(
        gate for gate in result.evidence["gate_results"] if gate["id"] == "G5_GIT"
    )["status"] == "fail"
    assert database_session.get(TaskRecord, "calculator-task").status == "fail"


def test_tampered_persisted_evidence_is_rejected_by_database(
    tmp_path: Path, database_session: Session
) -> None:
    repository = tmp_path / "calculator"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "calculator", repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=FixtureRuntime(),
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
        test_config=TestConfig(framework="pytest"),
        policy_engine=_allow_high_risk_actions(),
    )
    result = agent.execute(database_session, "calculator-task")
    evidence = database_session.scalars(
        select(EvidenceRecord).where(EvidenceRecord.run_id == result.run_id)
    ).one()
    original_metadata_json = evidence.metadata_json
    evidence.metadata_json = "{}"
    with pytest.raises(
        IntegrityError, match="cannot modify evidence for a passed Task"
    ):
        database_session.commit()
    database_session.rollback()

    persisted_evidence = database_session.get(EvidenceRecord, evidence.id)
    assert persisted_evidence is not None
    assert persisted_evidence.metadata_json == original_metadata_json


def test_missing_acceptance_criteria_blocks_task(
    tmp_path: Path, database_session: Session
) -> None:
    repository = tmp_path / "calculator"
    shutil.copytree(Path(__file__).parents[1] / "fixtures" / "calculator", repository)
    _make_git_repository(repository)
    _create_task(database_session, repository)
    task = database_session.get(TaskRecord, "calculator-task")
    assert task is not None
    task.acceptance_criteria_json = "[]"
    database_session.commit()
    agent = LocalCodingAgent(
        agent_id="local-agent-001",
        name="Local Coding Agent",
        runtime=FixtureRuntime(),
        workspace_manager=WorkspaceManager(
            tmp_path / "workspaces", control_repository=tmp_path / "control"
        ),
    )

    result = agent.execute(database_session, "calculator-task")

    assert result.state is AgentRunState.BLOCKED
    assert result.gate_decision == "blocked"
    assert database_session.get(TaskRecord, "calculator-task").status == "blocked"
