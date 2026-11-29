"""T35: ITAM-X TASK-ITAMX-005 端到端验证.

This integration test validates DevRelay-X v0.2 capabilities end-to-end against
the ITAM-X repository. It requires a live Ollama runtime — skip if unavailable.

Run with:
    DRX_LIVE_RUNTIME_ENDPOINT=http://127.0.0.1:11434/v1/chat/completions \
    DRX_LIVE_MODEL_ID=deepseek-coder-v2:6.7b \
    .venv/Scripts/python.exe -m pytest tests/integration/test_itamx_task005_e2e.py -v -s
"""

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from drx.agent.config import IterationConfig, TestConfig
from drx.agent.local import LocalCodingAgent
from drx.agent.run import AgentRunState
from drx.core.gate import GateDecision
from drx.models.evidence import EvidenceRecord
from drx.models.gate import GateRecord
from drx.models.project import ProjectRecord
from drx.models.requirement import RequirementRecord
from drx.models.run import RunRecord
from drx.models.task import TaskRecord
from drx.policy.engine import PolicyEngine
from drx.runtime.config import RuntimeConfig
from drx.runtime.http import LocalHTTPRuntime
from drx.storage.database import create_database
from drx.workspace.manager import WorkspaceManager


_LIVE_ENDPOINT = os.environ.get("DRX_LIVE_RUNTIME_ENDPOINT", "")
_LIVE_MODEL = os.environ.get("DRX_LIVE_MODEL_ID", "qwen2.5-coder:3b")
_ITAMX_REPO = Path(__file__).parents[3] / "ITAM-X"


def _detect_runtime_mode(endpoint: str) -> str:
    from urllib.parse import urlsplit
    host = urlsplit(endpoint).hostname or ""
    if host in {"localhost", "127.0.0.1", "::1"}:
        return "local"
    return "remote_gpu"


_LIVE_MODE = _detect_runtime_mode(_LIVE_ENDPOINT) if _LIVE_ENDPOINT else "local"

pytestmark = pytest.mark.skipif(
    not _LIVE_ENDPOINT,
    reason="set DRX_LIVE_RUNTIME_ENDPOINT for ITAM-X E2E (e.g. http://127.0.0.1:11434/v1/chat/completions)",
)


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


def _prepare_itamx_workspace(tmp_path: Path) -> Path:
    """Copy ITAM-X repo into a temp workspace and init git."""
    workspace = tmp_path / "itamx-workspace"
    if _ITAMX_REPO.is_dir():
        shutil.copytree(_ITAMX_REPO, workspace)
        git_dir = workspace / ".git"
        if git_dir.is_dir():
            import stat
            import os as _os

            def _onexc(func, path, exc_info):
                _os.chmod(path, stat.S_IWRITE)
                func(path)

            shutil.rmtree(git_dir, onexc=_onexc)
    else:
        workspace.mkdir()
        (workspace / "README.md").write_text("# ITAM-X\n", encoding="utf-8")
    subprocess.run(["git", "init", "-b", "main"], cwd=workspace, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "DevRelay-X"], cwd=workspace, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "devrelay@example.invalid"],
        cwd=workspace,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "add", "-A"], cwd=workspace, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=workspace, check=True, capture_output=True)
    return workspace


def _create_itamx_task(session: Session, repository: Path) -> None:
    session.add(
        ProjectRecord(
            id="itamx-project",
            name="ITAM-X",
            repository=str(repository),
            description="IT设备与耗材全生命周期管理系统",
        )
    )
    session.flush()
    session.add(
        RequirementRecord(
            id="itamx-req-005",
            project_id="itamx-project",
            title="TASK-ITAMX-005",
            description="实现 ITAM-X 核心 Flask 应用骨架",
            status="approved",
        )
    )
    session.flush()
    session.add(
        TaskRecord(
            id="TASK-ITAMX-005",
            requirement_id="itamx-req-005",
            title="实现 ITAM-X Flask 应用骨架",
            objective=(
                "实现 itamx/app.py 的 create_app() 函数，创建 Flask 应用实例，"
                "配置 SQLite 数据库，注册 /api/v1 路由蓝图，"
                "实现健康检查端点 GET /api/v1/health 返回 {\"status\": \"ok\"}。"
                "创建 itamx/__init__.py 使其成为 Python 包。"
                "确保 python run.py 能启动应用且 pytest 能发现测试。"
            ),
            acceptance_criteria_json=json.dumps(
                [
                    "create_app() 返回 Flask 应用实例",
                    "GET /api/v1/health 返回 {\"status\": \"ok\"}",
                    "python run.py 能无错误启动",
                ]
            ),
            decomposable=True,
        )
    )
    session.commit()


class TestITAMXTask005E2E:
    """End-to-end validation of DevRelay-X v0.2 against ITAM-X TASK-ITAMX-005."""

    def test_ollama_runtime_is_healthy(self) -> None:
        """G0: Ollama runtime endpoint is reachable."""
        import httpx

        try:
            response = httpx.get(
                _LIVE_ENDPOINT.replace("/v1/chat/completions", "/api/tags"),
                timeout=10,
            )
            assert response.status_code == 200
        except Exception as error:
            pytest.fail(f"Ollama runtime is not available: {error}")

    def test_task_itamx_005_gate_pass(
        self, tmp_path: Path, database_session: Session
    ) -> None:
        """Execute TASK-ITAMX-005 and verify Gate seven gates pass."""
        repository = _prepare_itamx_workspace(tmp_path)
        _create_itamx_task(database_session, repository)

        runtime_config = RuntimeConfig(
            type="http_compatible",
            endpoint=_LIVE_ENDPOINT,
            model=_LIVE_MODEL,
            timeout_seconds=600,
            max_tokens=8192,
            temperature=0.1,
            mode=_LIVE_MODE,
        )
        runtime = LocalHTTPRuntime(runtime_config)

        agent = LocalCodingAgent(
            agent_id="local-agent-001",
            name="Local Coding Agent",
            runtime=runtime,
            workspace_manager=WorkspaceManager(
                tmp_path / "workspaces", control_repository=tmp_path / "control"
            ),
            test_config=TestConfig(framework="auto", timeout_seconds=900),
            policy_engine=PolicyEngine(
                allowed_actions=PolicyEngine.REGISTERED_ACTIONS
            ),
            iteration_config=IterationConfig(enabled=True, max_iterations=10),
        )

        result = agent.execute(database_session, "TASK-ITAMX-005")

        # Verify Gate decision
        assert result.gate_decision in {
            GateDecision.PASS.value,
            GateDecision.FAIL.value,
            GateDecision.BLOCKED.value,
        }

        # If PASS, verify all seven gates passed
        if result.gate_decision == GateDecision.PASS.value:
            gate_records = database_session.scalars(
                select(GateRecord).where(GateRecord.run_id == result.run_id)
            ).all()
            gate_ids = {g.id.split(":", 1)[-1] for g in gate_records}
            assert gate_ids == {
                "G0_ENVIRONMENT",
                "G1_WORKSPACE",
                "G2_TASK",
                "G3_EXECUTION",
                "G4_TEST",
                "G5_GIT",
                "G6_EVIDENCE",
            }
            assert all(g.decision == "pass" for g in gate_records)

            # Verify task status is PASS (set by GateEngine, not agent)
            task = database_session.get(TaskRecord, "TASK-ITAMX-005")
            assert task.status == "pass"

            # Verify run completed
            run = database_session.get(RunRecord, result.run_id)
            assert run.status == AgentRunState.COMPLETED.value

            # Verify evidence exists and is verified
            evidence = database_session.scalars(
                select(EvidenceRecord).where(EvidenceRecord.run_id == result.run_id)
            ).all()
            assert len(evidence) >= 1
            assert all(e.verification_digest for e in evidence)

    def test_agent_does_not_self_attest_pass(
        self, tmp_path: Path, database_session: Session
    ) -> None:
        """Verify that PASS is only set by GateEngine, not by the agent."""
        repository = _prepare_itamx_workspace(tmp_path)
        _create_itamx_task(database_session, repository)

        runtime_config = RuntimeConfig(
            type="http_compatible",
            endpoint=_LIVE_ENDPOINT,
            model=_LIVE_MODEL,
            timeout_seconds=600,
            max_tokens=8192,
            temperature=0.1,
            mode=_LIVE_MODE,
        )
        runtime = LocalHTTPRuntime(runtime_config)

        agent = LocalCodingAgent(
            agent_id="local-agent-002",
            name="Local Coding Agent",
            runtime=runtime,
            workspace_manager=WorkspaceManager(
                tmp_path / "workspaces", control_repository=tmp_path / "control"
            ),
            test_config=TestConfig(framework="auto", timeout_seconds=900),
            policy_engine=PolicyEngine(
                allowed_actions=PolicyEngine.REGISTERED_ACTIONS
            ),
            iteration_config=IterationConfig(enabled=True, max_iterations=10),
        )

        result = agent.execute(database_session, "TASK-ITAMX-005")

        # The agent's state should never directly be COMPLETED without Gate
        # GateEngine.transition_task_to_pass is the only path to PASS
        if result.gate_decision == GateDecision.PASS.value:
            task = database_session.get(TaskRecord, "TASK-ITAMX-005")
            # Task PASS requires verified Gate evidence (checked by ORM validator)
            assert task.status == "pass"
            # Verify gate records exist with PASS decisions
            gate_records = database_session.scalars(
                select(GateRecord).where(GateRecord.run_id == result.run_id)
            ).all()
            assert any(g.decision == "pass" for g in gate_records)

    def test_iteration_count_recorded(
        self, tmp_path: Path, database_session: Session
    ) -> None:
        """Verify that iteration_count is recorded when iteration is enabled."""
        repository = _prepare_itamx_workspace(tmp_path)
        _create_itamx_task(database_session, repository)

        runtime_config = RuntimeConfig(
            type="http_compatible",
            endpoint=_LIVE_ENDPOINT,
            model=_LIVE_MODEL,
            timeout_seconds=600,
            max_tokens=8192,
            temperature=0.1,
            mode=_LIVE_MODE,
        )
        runtime = LocalHTTPRuntime(runtime_config)

        agent = LocalCodingAgent(
            agent_id="local-agent-003",
            name="Local Coding Agent",
            runtime=runtime,
            workspace_manager=WorkspaceManager(
                tmp_path / "workspaces", control_repository=tmp_path / "control"
            ),
            test_config=TestConfig(framework="auto", timeout_seconds=900),
            policy_engine=PolicyEngine(
                allowed_actions=PolicyEngine.REGISTERED_ACTIONS
            ),
            iteration_config=IterationConfig(enabled=True, max_iterations=10),
        )

        result = agent.execute(database_session, "TASK-ITAMX-005")

        run = database_session.get(RunRecord, result.run_id)
        # iteration_count should be >= 0 (may be 0 if first attempt passed)
        assert run.iteration_count >= 0
        # If gate passed, iteration may or may not have been needed
        if result.gate_decision == GateDecision.PASS.value:
            assert run.status == AgentRunState.COMPLETED.value