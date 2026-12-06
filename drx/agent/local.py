import hashlib
import json
import subprocess
import threading
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from drx.agent.capabilities import AgentCapabilities, AgentCapability
from drx.agent.coding_actions import (
    CodingActionError,
    CodingActionProtocol,
    CodingActionSyntaxError,
)
from drx.agent.config import IterationConfig, TestConfig
from drx.agent.feedback import FailureFeedbackBuilder
from drx.agent.iteration import IterationLoop
from drx.agent.run import AgentRun, AgentRunResult, AgentRunState
from drx.audit.events import EventLogger
from drx.core.gate import GateDecision, GateEngine, GateStatus
from drx.core.task import Task, TaskStatus, transition_task
from drx.evidence.execution import AgentEvidence, redact_secrets
from drx.evidence.git import GitEvidence, GitEvidenceCollector
from drx.evidence.test import TestEvidence
from drx.evidence.verifier import EvidenceVerificationError, EvidenceVerifier
from drx.execution.lifecycle import ExecutionLifecycle
from drx.execution.prompt import TaskPromptBuilder, TaskPromptInput
from drx.execution.test_runner import ExecutionCancelledError, TestRunner
from drx.git.service import GitService
from drx.models.agent import AgentRecord
from drx.models.evidence import EvidenceRecord
from drx.models.gate import GateRecord
from drx.models.project import ProjectRecord
from drx.models.requirement import RequirementRecord
from drx.models.run import RunRecord
from drx.models.task import TaskRecord
from drx.policy.engine import PolicyEngine
from drx.runtime.interface import ModelRuntime
from drx.runtime.scheduler import (
    RuntimeRequirements,
    RuntimeScheduler,
    RuntimeSelection,
)
from drx.workspace.manager import Workspace, WorkspaceError, WorkspaceManager


class AgentRunFailure(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        gate_id: str,
        state: AgentRunState = AgentRunState.BLOCKED,
    ) -> None:
        super().__init__(message)
        self.gate_id = gate_id
        self.state = state


@dataclass(slots=True)
class RuntimeExecutionContext:
    runtime: ModelRuntime
    scheduler: RuntimeScheduler | None
    requirements: RuntimeRequirements
    selection: RuntimeSelection | None = None
    excluded_node_ids: set[str] = field(default_factory=set)
    attempts: list[dict[str, Any]] = field(default_factory=list)


class LocalCodingAgent:
    def __init__(
        self,
        *,
        agent_id: str,
        name: str,
        runtime: ModelRuntime | RuntimeScheduler,
        workspace_manager: WorkspaceManager,
        test_config: TestConfig | None = None,
        policy_engine: PolicyEngine | None = None,
        allow_local_commit: bool = True,
        iteration_config: IterationConfig | None = None,
        runtime_requirements: RuntimeRequirements | None = None,
        structured_actions: bool = False,
        event_logger: EventLogger | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.name = name
        self.runtime = runtime
        self.workspace_manager = workspace_manager
        self.test_runner = TestRunner(test_config)
        self.prompt_builder = TaskPromptBuilder()
        self.evidence_verifier = EvidenceVerifier()
        self.gate_engine = GateEngine(self.evidence_verifier)
        self.policy_engine = policy_engine or PolicyEngine()
        self.allow_local_commit = allow_local_commit
        self.iteration_config = iteration_config or IterationConfig()
        self.runtime_requirements = runtime_requirements or RuntimeRequirements()
        self.feedback_builder = FailureFeedbackBuilder()
        self.structured_actions = structured_actions
        self._events = event_logger or EventLogger()
        self._cancel_requested = threading.Event()
        self.coding_action_protocol = (
            CodingActionProtocol(
                cancel_event=self._cancel_requested,
                capabilities=self.capabilities(),
            )
            if structured_actions
            else None
        )
        self._active_runtime: ModelRuntime | None = None
        self._active_run_id: str | None = None
        self._cancellation_error_classification: str | None = None

    def identify(self) -> dict[str, str]:
        return {"id": self.agent_id, "name": self.name, "type": "local-coding-agent"}

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            (
                AgentCapability("task-prompting", "Builds deterministic task prompts"),
                AgentCapability("runtime-health-check", "Checks model runtime availability"),
                AgentCapability("runtime-generation", "Requests model-generated changes"),
                AgentCapability("workspace-isolation", "Uses a managed Git workspace"),
                AgentCapability("workspace-context-read", "Reads permitted workspace context"),
                AgentCapability("unified-diff-only", "Applies validated unified diffs"),
                AgentCapability("tool-dispatch", "Dispatches policy-checked coding actions"),
                AgentCapability("tool-file-read", "Reads permitted workspace files"),
                AgentCapability("tool-list-files", "Lists permitted workspace files"),
                AgentCapability("tool-file-delete", "Deletes permitted workspace files"),
                AgentCapability("tool-run-test", "Runs the configured test suite"),
                AgentCapability("tool-git-status", "Reads real workspace Git status"),
                AgentCapability("tool-git-diff", "Reads real workspace Git diff"),
                AgentCapability("tool-file-write", "Creates or updates workspace files"),
                AgentCapability("tool-file-edit", "Edits workspace files by exact match"),
                AgentCapability("tool-search", "Searches permitted workspace files"),
                AgentCapability("test-execution", "Executes the configured Python test suite"),
                AgentCapability("git-evidence", "Collects status, diff, and commit evidence"),
                AgentCapability("git-commit", "Creates a managed local Git commit"),
                AgentCapability(
                    "iteration-retry",
                    "Retries failed tests within the configured iteration limit",
                ),
            )
        )

    def health_check(self) -> bool:
        return self.runtime.health_check()

    def prepare_workspace(
        self, workspace_id: str, repository: str, branch: str | None = None
    ) -> Workspace:
        try:
            return self.workspace_manager.create(
                workspace_id, repository, branch=branch
            )
        except (WorkspaceError, OSError, subprocess.TimeoutExpired) as error:
            raise AgentRunFailure(
                "workspace is unavailable or could not be prepared",
                gate_id="G1_WORKSPACE",
            ) from error

    def build_task_prompt(
        self,
        *,
        project_id: str,
        project_name: str,
        task_id: str,
        objective: str,
        acceptance_criteria: tuple[str, ...],
        workspace_path: str,
        workspace_context: str,
    ) -> str:
        prompt = self.prompt_builder.build(
            TaskPromptInput(
                project_id=project_id,
                project_name=project_name,
                task_id=task_id,
                objective=objective,
                acceptance_criteria=acceptance_criteria,
                workspace_path=workspace_path,
                required_tests=("Run the detected Python test suite.",),
                workspace_context=workspace_context,
            )
        )
        if not self.structured_actions:
            return prompt
        prefix, separator, _ = prompt.partition(
            "\nOutput format for NEW files"
        )
        if not separator:
            raise RuntimeError("structured coding-action prompt could not be built")
        return (
            prefix
            + "\n"
            + CodingActionProtocol.instructions()
            + "\n\nDo not merge, push, deploy, or modify Git remotes. "
            "Do not access or modify any repository outside the allowed workspace. "
            "Do not fabricate test output, Git state, or evidence. "
            "Only DevRelay-X evaluates acceptance and Gate results."
        )

    def request_cancel(self) -> bool:
        self._cancel_requested.set()
        runtime = self._active_runtime
        if runtime is None:
            return True
        try:
            return runtime.cancel()
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as error:
            self._cancellation_error_classification = type(error).__name__
            return False

    @property
    def active_run_id(self) -> str | None:
        return self._active_run_id

    def cancel_run(self, run_id: str) -> bool:
        if not run_id or run_id != self._active_run_id:
            return False
        return self.request_cancel()

    def _check_cancelled(self, gate_id: str) -> None:
        if self._cancel_requested.is_set():
            raise AgentRunFailure(
                "run cancellation was requested",
                gate_id=gate_id,
                state=AgentRunState.CANCELLED,
            )

    def start_run(
        self,
        session: Session,
        *,
        run_id: str,
        task_id: str,
        runtime_id: str,
    ) -> tuple[AgentRun, RunRecord]:
        agent_run = AgentRun(
            id=run_id,
            task_id=task_id,
            agent_id=self.agent_id,
            runtime_id=runtime_id,
        )
        record = RunRecord(
            id=run_id,
            task_id=task_id,
            agent_id=self.agent_id,
            runtime_id=runtime_id,
            status=agent_run.state.value,
            created_at=agent_run.started_at,
            started_at=agent_run.started_at,
        )
        session.add(record)
        if session.get(AgentRecord, self.agent_id) is None:
            session.add(
                AgentRecord(
                    id=self.agent_id,
                    name=self.name,
                    adapter_type="local-coding-agent",
                )
            )
        session.commit()
        return agent_run, record

    def execute(
        self,
        session: Session,
        task_id: str,
        *,
        branch: str | None = None,
    ) -> AgentRunResult:
        self._cancel_requested.clear()
        self._cancellation_error_classification = None
        task_record = session.get(TaskRecord, task_id)
        if task_record is None:
            raise ValueError(f"unknown task: {task_id}")
        requirement = session.get(RequirementRecord, task_record.requirement_id)
        project = (
            session.get(ProjectRecord, requirement.project_id)
            if requirement is not None
            else None
        )
        if requirement is None or project is None:
            raise ValueError("task is missing its requirement or project")

        run_id = uuid.uuid4().hex
        self._active_run_id = run_id
        if isinstance(self.runtime, RuntimeScheduler):
            scheduler: RuntimeScheduler | None = self.runtime
            runtime: ModelRuntime | None = None
            runtime_identity = {
                "type": "runtime_scheduler",
                "model": "automatic",
                "node_id": None,
                "endpoint": None,
                "mock": None,
                "backend": None,
                "transport": None,
                "stream": None,
            }
        else:
            scheduler = None
            runtime = self.runtime
            runtime_identity = runtime.identify()
        runtime_context = (
            RuntimeExecutionContext(
                runtime=runtime,
                scheduler=None,
                requirements=self.runtime_requirements,
            )
            if runtime is not None
            else None
        )
        self._active_runtime = runtime
        runtime_id = (
            f"{runtime_identity['type']}:{runtime_identity['model']}"
        )
        runtime_metadata: dict[str, Any] = {
            "runtime_type": runtime_identity["type"],
            "node_id": runtime_identity.get("node_id"),
            "endpoint": runtime_identity.get("endpoint"),
            "model": runtime_identity.get("model"),
            "request_id": None,
            "transport": runtime_identity.get("transport"),
            "stream": runtime_identity.get("stream"),
            "mock": runtime_identity.get("mock"),
            "inference_backend": runtime_identity.get("backend"),
            "started_at": None,
            "ended_at": None,
            "completion_status": "not_started",
            "error_classification": None,
            "token_usage": None,
        }
        agent_run, run_record = self.start_run(
            session, run_id=run_id, task_id=task_id, runtime_id=runtime_id
        )
        run_record.model = str(runtime_identity.get("model") or "")
        run_record.max_iterations = (
            self.iteration_config.max_iterations if self.structured_actions else 0
        )
        session.commit()
        self._emit(
            "run.started",
            task_id=task_id,
            run_id=run_id,
            source="AUTOMATED_SCRIPT",
            payload={
                "state": agent_run.state.value,
                "runtime_id": runtime_id,
                "model": str(runtime_identity.get("model") or ""),
                "mock": runtime_identity.get("mock"),
            },
        )
        checks: dict[str, bool | None | GateStatus] = {
            "G0_ENVIRONMENT": None,
            "G1_WORKSPACE": None,
            "G2_TASK": None,
            "G3_EXECUTION": None,
            "G4_TEST": None,
            "G5_GIT": None,
            "G6_EVIDENCE": None,
        }
        workspace: Workspace | None = None
        git_evidence: GitEvidence | None = None
        test_result: TestEvidence | None = None
        failure_reason = ""

        try:
            if self.structured_actions:
                self._transition_run(
                    session, agent_run, run_record, AgentRunState.QUEUED
                )
            self._check_cancelled("G0_ENVIRONMENT")
            self._transition_run(session, agent_run, run_record, AgentRunState.PREPARING)
            self._authorize("task.execute", "G2_TASK", checks)
            self._authorize("runtime.health_check", "G0_ENVIRONMENT", checks)
            try:
                if scheduler is not None:
                    selection = scheduler.select(self.runtime_requirements)
                    runtime = selection.runtime
                    runtime_context = RuntimeExecutionContext(
                        runtime=runtime,
                        scheduler=scheduler,
                        requirements=self.runtime_requirements,
                        selection=selection,
                    )
                    self._active_runtime = runtime
                    runtime_identity = selection.identity
                    runtime_id = (
                        f"{runtime_identity.get('type', 'runtime')}:"
                        f"{runtime_identity.get('model', 'unknown')}"
                    )
                    agent_run.runtime_id = runtime_id
                    run_record.runtime_id = runtime_id
                    run_record.model = str(runtime_identity.get("model") or "")
                    self._sync_runtime_metadata(
                        runtime_context,
                        agent_run,
                        run_record,
                        runtime_metadata,
                    )
                if runtime_context is None:
                    raise RuntimeError("runtime execution context was not selected")
                runtime_available = runtime_context.runtime.health_check()
                self._check_cancelled("G0_ENVIRONMENT")
            except AgentRunFailure:
                raise
            except (httpx.HTTPError, RuntimeError) as error:
                runtime_metadata["error_classification"] = type(error).__name__
                runtime_metadata["completion_status"] = "error"
                raise AgentRunFailure(
                    "no configured model runtime satisfies the task requirements",
                    gate_id="G0_ENVIRONMENT",
                ) from error
            if runtime_context is None or not runtime_available:
                raise AgentRunFailure(
                    "configured model runtime is unavailable",
                    gate_id="G0_ENVIRONMENT",
                )
            checks["G0_ENVIRONMENT"] = True

            if not task_record.objective.strip():
                raise AgentRunFailure("task objective is empty", gate_id="G2_TASK")
            try:
                raw_criteria = json.loads(task_record.acceptance_criteria_json)
            except (TypeError, json.JSONDecodeError) as error:
                raise AgentRunFailure(
                    "task acceptance criteria are invalid", gate_id="G2_TASK"
                ) from error
            if (
                not isinstance(raw_criteria, list)
                or not raw_criteria
                or not all(
                    isinstance(item, str) and item.strip() for item in raw_criteria
                )
            ):
                raise AgentRunFailure(
                    "task must include acceptance criteria", gate_id="G2_TASK"
                )
            criteria = tuple(
                item for item in raw_criteria if isinstance(item, str)
            )
            try:
                task = Task(
                    task_record.id,
                    task_record.requirement_id,
                    task_record.title,
                    TaskStatus(task_record.status),
                )
                task = transition_task(task, TaskStatus.IN_PROGRESS)
            except ValueError as error:
                raise AgentRunFailure(
                    "task is not in an executable state", gate_id="G2_TASK"
                ) from error
            task_record.status = task.status.value
            checks["G2_TASK"] = True
            session.commit()

            self._transition_run(session, agent_run, run_record, AgentRunState.RUNNING)
            self._authorize("workspace.create", "G1_WORKSPACE", checks)
            if self.structured_actions:
                repository_source = Path(project.repository).expanduser()
                if repository_source.is_symlink() or not repository_source.is_dir():
                    raise AgentRunFailure(
                        "A400 production runs require an approved local Git workspace",
                        gate_id="G1_WORKSPACE",
                    )
            workspace = self.prepare_workspace(
                f"run-{run_id}", project.repository, branch
            )
            self._check_cancelled("G1_WORKSPACE")
            run_record.workspace_id = workspace.id
            run_record.workspace = str(workspace.repository)
            run_record.initial_commit = workspace.initial_head
            checks["G1_WORKSPACE"] = True
            session.commit()

            try:
                self._authorize("workspace.context.read", "G1_WORKSPACE", checks)
                context = self.workspace_manager.collect_context(workspace)
            except (WorkspaceError, OSError, subprocess.SubprocessError) as error:
                raise AgentRunFailure(
                    "workspace context could not be collected",
                    gate_id="G1_WORKSPACE",
                ) from error
            prompt = self.build_task_prompt(
                project_id=project.id,
                project_name=project.name,
                task_id=task_record.id,
                objective=task_record.objective,
                acceptance_criteria=criteria,
                workspace_path=str(workspace.repository),
                workspace_context=context,
            )
            self._authorize("runtime.generate", "G3_EXECUTION", checks)
            collector = GitEvidenceCollector(workspace.repository)
            try:
                if self.structured_actions:
                    runtime_metadata["coding_actions"] = []
                    self._generate_structured_actions(
                        session=session,
                        prompt=prompt,
                        run_id=run_id,
                        workspace=workspace,
                        runtime_context=runtime_context,
                        agent_run=agent_run,
                        run_record=run_record,
                        checks=checks,
                        runtime_metadata=runtime_metadata,
                        repair_iteration=0,
                    )
                    self._authorize("git.collect_evidence", "G5_GIT", checks)
                    git_evidence = collector.collect(workspace.initial_head)
                else:
                    runtime_metadata["started_at"] = datetime.now(UTC).isoformat()
                    runtime_metadata["completion_status"] = "running"
                    patch = self._generate_with_failover(prompt, runtime_context)
                    runtime_metadata["completion_status"] = "completed"
                    self._sync_runtime_metadata(
                        runtime_context,
                        agent_run,
                        run_record,
                        runtime_metadata,
                    )
            except AgentRunFailure:
                raise
            except (httpx.HTTPError, RuntimeError, ValueError) as error:
                if self._cancel_requested.is_set():
                    raise AgentRunFailure(
                        "run cancellation was requested",
                        gate_id="G3_EXECUTION",
                        state=AgentRunState.CANCELLED,
                    ) from error
                runtime_metadata["agent_execution_status"] = "failed"
                runtime_metadata["agent_error_classification"] = type(error).__name__
                runtime_metadata["agent_error_message"] = redact_secrets(
                    str(error)
                )[:500]
                runtime_metadata["agent_error_stage"] = runtime_metadata.get(
                    "coding_action_stage", "generate"
                )
                if isinstance(error, CodingActionError):
                    runtime_metadata["coding_action_error_classification"] = (
                        type(error).__name__
                    )
                    runtime_metadata["coding_action_error_message"] = redact_secrets(
                        str(error)
                    )[:500]
                if (
                    not self.structured_actions
                    or runtime_metadata["agent_error_stage"] == "generate"
                ):
                    runtime_metadata["completion_status"] = "error"
                raise AgentRunFailure(
                    (
                        "structured coding actions failed"
                        if self.structured_actions
                        else "model runtime failed during generation"
                    ),
                    gate_id="G3_EXECUTION",
                    state=AgentRunState.FAILED,
                ) from error
            if not self.structured_actions:
                try:
                    self._authorize("workspace.apply_diff", "G3_EXECUTION", checks)
                    if "===FILE:" in patch or "===INSERT:" in patch:
                        collector.write_files(patch)
                    else:
                        collector.apply_patch(patch)
                    self._authorize("git.collect_evidence", "G5_GIT", checks)
                    git_evidence = collector.collect(workspace.initial_head)
                except PermissionError as error:
                    raise AgentRunFailure(
                        "runtime diff violates workspace security restrictions",
                        gate_id="G3_EXECUTION",
                    ) from error
                except (RuntimeError, ValueError, subprocess.SubprocessError) as error:
                    raise AgentRunFailure(
                        f"runtime did not produce applicable file content or diff: {error}",
                        gate_id="G3_EXECUTION",
                    ) from error

            checks["G3_EXECUTION"] = bool(git_evidence.diff.strip())
            if not checks["G3_EXECUTION"]:
                raise AgentRunFailure(
                    "model produced no verifiable workspace changes",
                    gate_id="G3_EXECUTION",
                    state=AgentRunState.FAILED,
                )
            task = transition_task(task, TaskStatus.IMPLEMENTED)
            task_record.status = task.status.value
            session.flush()
            task = transition_task(task, TaskStatus.VERIFYING)
            task_record.status = task.status.value
            self._transition_run(session, agent_run, run_record, AgentRunState.CHANGED)
            self._transition_run(session, agent_run, run_record, AgentRunState.TESTING)
            session.commit()

            try:
                self._authorize("tests.run", "G4_TEST", checks)
                self._check_cancelled("G4_TEST")
                self._emit(
                    "test.started",
                    task_id=task_id,
                    run_id=run_id,
                    source="AUTOMATED_SCRIPT",
                    payload={"stage": "run"},
                )
                if self.structured_actions:
                    test_result = self.test_runner.run(
                        workspace.repository,
                        cancel_event=self._cancel_requested,
                    )
                else:
                    test_result = self.test_runner.run(workspace.repository)
                self._check_cancelled("G4_TEST")
                runtime_metadata.setdefault("test_runs", []).append(
                    {"iteration": 0, **test_result.to_dict()}
                )
                self._emit(
                    "test.completed" if test_result.passed else "test.failed",
                    task_id=task_id,
                    run_id=run_id,
                    source="AUTOMATED_SCRIPT",
                    payload={
                        "framework": test_result.framework,
                        "exit_code": test_result.exit_code,
                        "passed": test_result.passed,
                        "tests_run": test_result.tests_run,
                    },
                )
            except AgentRunFailure:
                raise
            except ExecutionCancelledError as error:
                raise AgentRunFailure(
                    "test execution was cancelled",
                    gate_id="G4_TEST",
                    state=AgentRunState.CANCELLED,
                ) from error
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                raise AgentRunFailure(
                    "no configured Python test suite could be found",
                    gate_id="G4_TEST",
                ) from error
            checks["G4_TEST"] = test_result.passed
            test_state = (
                AgentRunState.TEST_PASS
                if test_result.passed
                else AgentRunState.TEST_FAIL
            )
            self._transition_run(session, agent_run, run_record, test_state)
            if test_result.passed:
                if git_evidence is None or workspace is None:
                    raise AgentRunFailure(
                        "pre-test Git evidence is unavailable",
                        gate_id="G5_GIT",
                        state=AgentRunState.FAILED,
                    )
                try:
                    self._authorize("git.collect_evidence", "G5_GIT", checks)
                    post_test_git = collector.collect(workspace.initial_head)
                except (RuntimeError, subprocess.SubprocessError) as error:
                    raise AgentRunFailure(
                        "Git evidence could not be collected after tests",
                        gate_id="G5_GIT",
                        state=AgentRunState.FAILED,
                    ) from error
                if (
                    post_test_git.final_head != git_evidence.final_head
                    or post_test_git.branch != git_evidence.branch
                    or post_test_git.changed_files != git_evidence.changed_files
                    or post_test_git.diff != git_evidence.diff
                ):
                    git_evidence = post_test_git
                    checks["G4_TEST"] = None
                    raise AgentRunFailure(
                        "workspace changed during test execution; test results cannot "
                        "be bound to the committed diff",
                        gate_id="G4_TEST",
                        state=AgentRunState.FAILED,
                    )
            if not test_result.passed and self.iteration_config.enabled:
                test_result, git_evidence = self._iterate_to_pass(
                    session=session,
                    agent_run=agent_run,
                    run_record=run_record,
                    checks=checks,
                    workspace=workspace,
                    collector=collector,
                    initial_prompt=prompt,
                    test_result=test_result,
                    git_evidence=git_evidence,
                    run_id=run_id,
                    runtime_context=runtime_context,
                    runtime_metadata=runtime_metadata,
                )
                if test_result.passed and git_evidence is not None:
                    try:
                        self._authorize("git.collect_evidence", "G5_GIT", checks)
                        post_test_git = collector.collect(workspace.initial_head)
                    except (RuntimeError, subprocess.SubprocessError) as error:
                        raise AgentRunFailure(
                            "Git evidence could not be collected after tests",
                            gate_id="G5_GIT",
                            state=AgentRunState.FAILED,
                        ) from error
                    if (
                        post_test_git.final_head != git_evidence.final_head
                        or post_test_git.branch != git_evidence.branch
                        or post_test_git.changed_files != git_evidence.changed_files
                        or post_test_git.diff != git_evidence.diff
                    ):
                        git_evidence = post_test_git
                        checks["G4_TEST"] = None
                        raise AgentRunFailure(
                            "workspace changed during test execution; test results cannot "
                            "be bound to the committed diff",
                            gate_id="G4_TEST",
                            state=AgentRunState.FAILED,
                        )
            if not test_result.passed:
                task = transition_task(task, TaskStatus.FAIL)
                task_record.status = task.status.value
            session.commit()

            commit_failed = False
            if test_result.passed and self.allow_local_commit:
                self._check_cancelled("G5_GIT")
                self._authorize("git.commit", "G5_GIT", checks)
                try:
                    GitService(
                        workspace.repository, allow_local_commit=True
                    ).commit(f"DevRelay-X task {task_record.id}")
                except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                    commit_failed = True
                    failure_reason = f"local workspace commit failed: {error}"

            try:
                self._authorize("git.collect_evidence", "G5_GIT", checks)
                git_evidence = collector.collect(workspace.initial_head)
            except (RuntimeError, subprocess.SubprocessError) as error:
                raise AgentRunFailure(
                    "Git evidence could not be collected", gate_id="G5_GIT"
                ) from error
            self._emit(
                "git.diff.created",
                task_id=task_id,
                run_id=run_id,
                source="AUTOMATED_SCRIPT",
                payload={
                    "changed_files": list(git_evidence.changed_files),
                    "diff_summary": git_evidence.diff_summary,
                    "commit_created": git_evidence.commit_created,
                },
            )
            if git_evidence.commit_created:
                self._emit(
                    "git.commit.created",
                    task_id=task_id,
                    run_id=run_id,
                    source="AUTOMATED_SCRIPT",
                    payload={
                        "commit": git_evidence.final_head,
                        "commit_created": True,
                    },
                )
            checks["G5_GIT"] = (
                not commit_failed
                and bool(git_evidence.changed_files)
                and git_evidence.commit_created
            )
            self._transition_run(
                session, agent_run, run_record, AgentRunState.EVIDENCE_COLLECTED
            )
            session.commit()
        except AgentRunFailure as error:
            failure_reason = str(error)
            if error.gate_id in checks and checks[error.gate_id] is None:
                checks[error.gate_id] = None
            if agent_run.state not in {
                AgentRunState.FAILED,
                AgentRunState.BLOCKED,
                AgentRunState.CANCELLED,
            }:
                self._transition_run(session, agent_run, run_record, error.state)
            if task_record.status in {
                TaskStatus.CREATED.value,
                TaskStatus.ASSIGNED.value,
                TaskStatus.IN_PROGRESS.value,
                TaskStatus.IMPLEMENTED.value,
                TaskStatus.VERIFYING.value,
            }:
                target_status = (
                    TaskStatus.CANCELLED
                    if error.state is AgentRunState.CANCELLED
                    else TaskStatus.BLOCKED
                )
                blocked_task = transition_task(
                    Task(task_record.id, task_record.requirement_id, task_record.title,
                         TaskStatus(task_record.status)),
                    target_status,
                )
                task_record.status = blocked_task.status.value
            session.commit()
            self._emit(
                (
                    "run.blocked"
                    if error.state
                    in {AgentRunState.BLOCKED, AgentRunState.CANCELLED}
                    else "run.failed"
                ),
                task_id=task_id,
                run_id=run_id,
                source="AUTOMATED_SCRIPT",
                payload={
                    "state": error.state.value,
                    "failure_reason": redact_secrets(failure_reason),
                },
            )

        ended_at = datetime.now(UTC)
        if runtime_context is not None:
            self._sync_runtime_metadata(
                runtime_context,
                agent_run,
                run_record,
                runtime_metadata,
            )
        reported_runtime_metadata = getattr(
            runtime_context.runtime if runtime_context is not None else self.runtime,
            "last_execution_metadata",
            None,
        )
        if isinstance(reported_runtime_metadata, dict):
            runtime_metadata.update(reported_runtime_metadata)
        runtime_metadata["ended_at"] = (
            runtime_metadata.get("ended_at") or ended_at.isoformat()
        )
        runtime_metadata["cancellation_requested"] = self._cancel_requested.is_set()
        if self._cancellation_error_classification is not None:
            runtime_metadata["cancellation_error_classification"] = (
                self._cancellation_error_classification
            )
        provisional_evidence = AgentEvidence(
            task_id=task_id,
            run_id=run_id,
            agent_id=self.agent_id,
            runtime_id=runtime_id,
            workspace=str(workspace.repository) if workspace else "",
            started_at=agent_run.started_at,
            ended_at=ended_at,
            initial_commit=workspace.initial_head if workspace else "",
            final_commit=git_evidence.final_head if git_evidence else "",
            branch=git_evidence.branch if git_evidence else "",
            commit_created=git_evidence.commit_created if git_evidence else False,
            changed_files=git_evidence.changed_files if git_evidence else (),
            test_command=test_result.command if test_result else (),
            test_exit_code=test_result.exit_code if test_result else None,
            test_stdout=test_result.stdout if test_result else "",
            test_stderr=test_result.stderr if test_result else "",
            test_output=(
                (test_result.stdout + "\n" + test_result.stderr)
                if test_result
                else ""
            ),
            test_duration_seconds=test_result.duration_seconds if test_result else None,
            git_status=git_evidence.status if git_evidence else "",
            diff_summary=git_evidence.diff_summary if git_evidence else "",
            diff=git_evidence.diff if git_evidence else "",
            execution_result="pending",
            failure_reason=failure_reason,
            state_transitions=tuple(agent_run.transitions),
            runtime_metadata=runtime_metadata,
            workspace_id=workspace.id if workspace else "",
            created_at=run_record.created_at,
            iteration_count=run_record.iteration_count,
            max_iterations=run_record.max_iterations,
            test_passed=test_result.passed if test_result else None,
            tests_run=test_result.tests_run if test_result else 0,
        )
        evidence_row = EvidenceRecord(
            id=uuid.uuid4().hex,
            task_id=task_id,
            run_id=run_id,
            type="execution",
            producer=self.agent_id,
            result="pending",
            metadata_json=json.dumps(provisional_evidence.to_dict(), ensure_ascii=True),
        )
        session.add(evidence_row)
        run_record.final_commit = provisional_evidence.final_commit
        session.flush()
        verified_evidence = None
        if (
            task_record.status == TaskStatus.VERIFYING
            and agent_run.state is AgentRunState.EVIDENCE_COLLECTED
            and test_result is not None
            and git_evidence is not None
        ):
            try:
                verified_evidence = self.evidence_verifier.attest(
                    task=task_record,
                    run=agent_run,
                    run_record=run_record,
                    evidence_record=evidence_row,
                    evidence=provisional_evidence,
                    git_evidence=git_evidence,
                    test_evidence=test_result,
                )
            except EvidenceVerificationError as error:
                verification_failure = (
                    f"execution evidence could not be verified: {error}"
                )
                failure_reason = (
                    f"{failure_reason}; {verification_failure}"
                    if failure_reason
                    else verification_failure
                )
        else:
            missing_evidence = []
            if task_record.status != TaskStatus.VERIFYING:
                missing_evidence.append(f"task status is {task_record.status!r}")
            if agent_run.state is not AgentRunState.EVIDENCE_COLLECTED:
                missing_evidence.append(f"run state is {agent_run.state.value!r}")
            if test_result is None:
                missing_evidence.append("test evidence is unavailable")
            if git_evidence is None:
                missing_evidence.append("Git evidence is unavailable")
            evidence_blocker = (
                "execution evidence could not be attested: "
                + ", ".join(missing_evidence)
            )
            if not failure_reason:
                failure_reason = evidence_blocker
        provisional_evidence = replace(
            provisional_evidence,
            failure_reason=redact_secrets(failure_reason),
        )
        checks["G6_EVIDENCE"] = verified_evidence is not None

        gate_evaluation = self.gate_engine.evaluate_gates(
            checks,
            evidence=verified_evidence,
            task_id=task_id,
            run_id=run_id,
            agent_id=self.agent_id,
        )
        gate_decision = gate_evaluation.decision
        gate_results = gate_evaluation.results
        if agent_run.state in {
            AgentRunState.TEST_PASS,
            AgentRunState.TEST_FAIL,
        }:
            self._transition_run(
                session, agent_run, run_record, AgentRunState.EVIDENCE_COLLECTED
            )
        if agent_run.state == AgentRunState.EVIDENCE_COLLECTED:
            self._transition_run(
                session, agent_run, run_record, AgentRunState.GATE_PENDING
            )
        if agent_run.state == AgentRunState.GATE_PENDING:
            final_state = (
                AgentRunState.COMPLETED
                if gate_decision == GateDecision.PASS
                else AgentRunState.FAILED
                if gate_decision == GateDecision.FAIL
                else AgentRunState.BLOCKED
            )
            self._transition_run(session, agent_run, run_record, final_state)
            self._emit(
                (
                    "run.completed"
                    if final_state == AgentRunState.COMPLETED
                    else "run.failed"
                    if final_state == AgentRunState.FAILED
                    else "run.blocked"
                ),
                task_id=task_id,
                run_id=run_id,
                source="AUTOMATED_SCRIPT",
                payload={
                    "state": final_state.value,
                    "gate_decision": gate_decision.value,
                },
            )

        if gate_decision == GateDecision.FAIL and task_record.status == TaskStatus.VERIFYING:
            self._transition_task_record(task_record, TaskStatus.FAIL)
        elif gate_decision in {GateDecision.BLOCKED, GateDecision.HOLD} and task_record.status in {
            TaskStatus.CREATED.value,
            TaskStatus.ASSIGNED.value,
            TaskStatus.IN_PROGRESS.value,
            TaskStatus.IMPLEMENTED.value,
            TaskStatus.VERIFYING.value,
        }:
            self._transition_task_record(task_record, TaskStatus.BLOCKED)

        evidence = replace(
            provisional_evidence,
            execution_result=gate_decision.value,
            gate_decision=gate_decision.value,
            gate_results=tuple(
                {"id": result.id, "status": result.status.value, "reason": result.reason}
                for result in gate_results
            ),
            state_transitions=tuple(agent_run.transitions),
            verification_digest=(
                verified_evidence.evidence_digest if verified_evidence else ""
            ),
        )
        evidence_data = evidence.to_dict()
        evidence_json = json.dumps(evidence_data, ensure_ascii=True)
        run_record.ended_at = ended_at
        run_record.finished_at = ended_at
        run_record.final_commit = evidence.final_commit
        run_record.evidence_json = evidence_json
        run_record.failure_reason = redact_secrets(failure_reason)
        evidence_row.result = gate_decision.value
        evidence_row.metadata_json = evidence_json
        evidence_row.verification_digest = evidence.verification_digest
        self._emit(
            "evidence.created",
            task_id=task_id,
            run_id=run_id,
            source="AUTOMATED_SCRIPT",
            payload={
                "evidence_id": evidence_row.id,
                "result": evidence_row.result,
                "verification_digest": evidence_row.verification_digest,
            },
        )
        for result in gate_results:
            session.add(
                GateRecord(
                    id=f"{run_id}:{result.id}",
                    task_id=task_id,
                    run_id=run_id,
                    decision=result.status.value,
                    reason=result.reason,
                )
            )
        for result in gate_results:
            self._emit(
                "gate.changed",
                task_id=task_id,
                run_id=run_id,
                source="AUTOMATED_SCRIPT",
                payload={
                    "gate_id": result.id,
                    "status": result.status.value,
                    "reason": result.reason,
                },
            )
        session.flush()
        if gate_decision == GateDecision.PASS:
            self.gate_engine.transition_task_to_pass(
                task_record,
                gate_evaluation,
                run_record=run_record,
                evidence_record=evidence_row,
            )
        session.commit()
        self._active_runtime = None
        self._active_run_id = None
        return AgentRunResult(run_id, agent_run.state, gate_decision.value, evidence_data)

    def _iterate_to_pass(
        self,
        *,
        session: Session,
        agent_run: AgentRun,
        run_record: RunRecord,
        checks: dict[str, bool | None | GateStatus],
        workspace: Workspace,
        collector: GitEvidenceCollector,
        initial_prompt: str,
        test_result: TestEvidence,
        git_evidence: GitEvidence | None,
        run_id: str,
        runtime_context: RuntimeExecutionContext,
        runtime_metadata: dict[str, Any],
    ) -> tuple[TestEvidence, GitEvidence | None]:
        iteration_loop = IterationLoop(run_id, self.iteration_config)
        while not test_result.passed and iteration_loop.should_continue():
            iteration_loop.increment()
            self._authorize("iteration.retry", "G3_EXECUTION", checks)
            self._transition_run(
                session,
                agent_run,
                run_record,
                (
                    AgentRunState.REPAIRING
                    if self.structured_actions
                    else AgentRunState.ITERATING
                ),
            )
            feedback = self.feedback_builder.build(
                failed_tests_output=test_result.stdout + "\n" + test_result.stderr,
                current_diff=git_evidence.diff if git_evidence else "",
                iteration_index=iteration_loop.iteration_count,
                test_command=test_result.command,
                exit_code=test_result.exit_code,
                stdout=test_result.stdout,
                stderr=test_result.stderr,
                current_code=self.workspace_manager.collect_context(workspace),
            )
            combined_prompt = initial_prompt + "\n" + feedback
            self._check_cancelled("G3_EXECUTION")
            if not self.structured_actions:
                collector.reset_to(workspace.initial_head)
            if self.structured_actions:
                try:
                    self._generate_structured_actions(
                        session=session,
                        prompt=combined_prompt,
                        run_id=run_id,
                        workspace=workspace,
                        runtime_context=runtime_context,
                        agent_run=agent_run,
                        run_record=run_record,
                        checks=checks,
                        runtime_metadata=runtime_metadata,
                        repair_iteration=iteration_loop.iteration_count,
                    )
                    self._authorize("git.collect_evidence", "G5_GIT", checks)
                    git_evidence = collector.collect(workspace.initial_head)
                except AgentRunFailure:
                    for record in iteration_loop.records:
                        session.add(record)
                    run_record.iteration_count = iteration_loop.iteration_count
                    session.commit()
                    raise
                except (httpx.HTTPError, RuntimeError, ValueError) as error:
                    for record in iteration_loop.records:
                        session.add(record)
                    run_record.iteration_count = iteration_loop.iteration_count
                    session.commit()
                    if self._cancel_requested.is_set():
                        raise AgentRunFailure(
                            "run cancellation was requested",
                            gate_id="G3_EXECUTION",
                            state=AgentRunState.CANCELLED,
                        ) from error
                    raise AgentRunFailure(
                        f"iteration {iteration_loop.iteration_count} structured actions failed",
                        gate_id="G3_EXECUTION",
                        state=AgentRunState.FAILED,
                    ) from error
            else:
                self._transition_run(
                    session, agent_run, run_record, AgentRunState.RUNNING
                )
                try:
                    patch = self._generate_with_failover(
                        combined_prompt,
                        runtime_context,
                    )
                except (httpx.HTTPError, RuntimeError, ValueError) as error:
                    for record in iteration_loop.records:
                        session.add(record)
                    run_record.iteration_count = iteration_loop.iteration_count
                    session.commit()
                    raise AgentRunFailure(
                        f"iteration {iteration_loop.iteration_count} runtime failed: {error}",
                        gate_id="G3_EXECUTION",
                        state=AgentRunState.FAILED,
                    ) from error
                try:
                    if "===FILE:" in patch or "===INSERT:" in patch:
                        collector.write_files(patch)
                    else:
                        collector.apply_patch(patch)
                    git_evidence = collector.collect(workspace.initial_head)
                except (
                    PermissionError,
                    RuntimeError,
                    ValueError,
                    subprocess.SubprocessError,
                ):
                    iteration_loop.record(combined_prompt, outcome="apply_error")
                    run_record.iteration_count = iteration_loop.iteration_count
                    session.commit()
                    continue
            checks["G3_EXECUTION"] = bool(git_evidence.diff.strip())
            self._transition_run(
                session, agent_run, run_record, AgentRunState.CHANGED
            )
            self._transition_run(
                session, agent_run, run_record, AgentRunState.TESTING
            )
            try:
                self._check_cancelled("G4_TEST")
                self._emit(
                    "test.started",
                    task_id=task_id,
                    run_id=run_id,
                    source="AUTOMATED_SCRIPT",
                    payload={
                        "stage": "run",
                        "iteration": iteration_loop.iteration_count,
                    },
                )
                if self.structured_actions:
                    test_result = self.test_runner.run(
                        workspace.repository,
                        cancel_event=self._cancel_requested,
                    )
                else:
                    test_result = self.test_runner.run(workspace.repository)
                self._check_cancelled("G4_TEST")
                runtime_metadata.setdefault("test_runs", []).append(
                    {
                        "iteration": iteration_loop.iteration_count,
                        **test_result.to_dict(),
                    }
                )
                self._emit(
                    "test.completed" if test_result.passed else "test.failed",
                    task_id=task_id,
                    run_id=run_id,
                    source="AUTOMATED_SCRIPT",
                    payload={
                        "framework": test_result.framework,
                        "exit_code": test_result.exit_code,
                        "passed": test_result.passed,
                        "tests_run": test_result.tests_run,
                        "iteration": iteration_loop.iteration_count,
                    },
                )
            except AgentRunFailure:
                for record in iteration_loop.records:
                    session.add(record)
                run_record.iteration_count = iteration_loop.iteration_count
                session.commit()
                raise
            except ExecutionCancelledError as error:
                for record in iteration_loop.records:
                    session.add(record)
                run_record.iteration_count = iteration_loop.iteration_count
                session.commit()
                raise AgentRunFailure(
                    "test execution was cancelled",
                    gate_id="G4_TEST",
                    state=AgentRunState.CANCELLED,
                ) from error
            except (
                OSError,
                RuntimeError,
                subprocess.SubprocessError,
            ) as error:
                for record in iteration_loop.records:
                    session.add(record)
                run_record.iteration_count = iteration_loop.iteration_count
                session.commit()
                raise AgentRunFailure(
                    f"iteration {iteration_loop.iteration_count} test execution failed: {error}",
                    gate_id="G4_TEST",
                    state=AgentRunState.FAILED,
                ) from error
            checks["G4_TEST"] = test_result.passed
            test_state = (
                AgentRunState.TEST_PASS
                if test_result.passed
                else AgentRunState.TEST_FAIL
            )
            self._transition_run(session, agent_run, run_record, test_state)
            iteration_loop.record(
                combined_prompt,
                test_result_ref=(
                    test_result.command[0] if test_result.command else ""
                ),
                outcome="pass" if test_result.passed else "fail",
            )
            for record in iteration_loop.records:
                session.add(record)
            run_record.iteration_count = iteration_loop.iteration_count
            session.commit()
        return test_result, git_evidence

    def _generate_structured_actions(
        self,
        *,
        session: Session,
        prompt: str,
        run_id: str,
        workspace: Workspace,
        runtime_context: RuntimeExecutionContext,
        agent_run: AgentRun,
        run_record: RunRecord,
        checks: dict[str, bool | None | GateStatus],
        runtime_metadata: dict[str, Any],
        repair_iteration: int,
    ) -> None:
        protocol = self.coding_action_protocol
        if protocol is None:
            raise RuntimeError("structured coding actions are not enabled")
        current_prompt = prompt
        action_count = 0
        format_repair_used = False
        action_evidence = runtime_metadata.setdefault("coding_actions", [])
        if not isinstance(action_evidence, list):
            raise RuntimeError("coding-action evidence storage is invalid")

        for round_index in range(5):
            self._check_cancelled("G3_EXECUTION")
            self._transition_run(
                session,
                agent_run,
                run_record,
                AgentRunState.MODEL_THINKING,
            )
            self._authorize("runtime.generate", "G3_EXECUTION", checks)
            runtime_metadata["started_at"] = (
                runtime_metadata.get("started_at") or datetime.now(UTC).isoformat()
            )
            runtime_metadata["completion_status"] = "running"
            runtime_metadata["coding_action_stage"] = "generate"
            self._emit(
                "model.started",
                task_id=run_record.task_id,
                run_id=run_id,
                source="AI_GENERATED",
                payload={"stage": "generate", "round": round_index},
            )
            try:
                output = self._generate_with_failover(current_prompt, runtime_context)
            except (httpx.HTTPError, RuntimeError, ValueError) as error:
                self._emit(
                    "model.failed",
                    task_id=run_record.task_id,
                    run_id=run_id,
                    source="AI_GENERATED",
                    payload={
                        "stage": "generate",
                        "error_classification": type(error).__name__,
                    },
                )
                raise
            runtime_metadata["completion_status"] = "completed"
            self._emit(
                "model.completed",
                task_id=run_record.task_id,
                run_id=run_id,
                source="AI_GENERATED",
                payload={
                    "stage": "generate",
                    "round": round_index,
                    "runtime": self._runtime_attempt_metadata(runtime_context.runtime)
                    if runtime_context is not None
                    else {},
                },
            )
            self._check_cancelled("G3_EXECUTION")
            self._sync_runtime_metadata(
                runtime_context,
                agent_run,
                run_record,
                runtime_metadata,
            )
            self._transition_run(
                session,
                agent_run,
                run_record,
                AgentRunState.APPLYING_PATCH,
            )
            runtime_metadata["coding_action_stage"] = "parse"
            runtime_metadata["coding_action_response_length"] = len(output)
            runtime_metadata["coding_action_response_sha256"] = hashlib.sha256(
                output.encode("utf-8")
            ).hexdigest()
            try:
                plan = protocol.parse(output)
            except CodingActionSyntaxError as first_error:
                # Permit at most one syntax-only repair across the entire run.
                if format_repair_used:
                    runtime_metadata["coding_action_error_classification"] = (
                        type(first_error).__name__
                    )
                    runtime_metadata["coding_action_error_message"] = (
                        redact_secrets(str(first_error))[:500]
                    )
                    raise

                format_repair_used = True
                runtime_metadata["coding_action_format_repair_count"] = 1
                runtime_metadata["coding_action_format_repair_trigger"] = (
                    type(first_error).__name__
                )

                self._transition_run(
                    session,
                    agent_run,
                    run_record,
                    AgentRunState.MODEL_THINKING,
                )
                self._authorize("runtime.generate", "G3_EXECUTION", checks)
                runtime_metadata["completion_status"] = "running"
                runtime_metadata["coding_action_stage"] = "format_repair"

                repair_prompt = (
                    current_prompt
                    + "\n\nFORMAT REPAIR REQUIRED: Your previous response "
                    "was not valid JSON. Return exactly one JSON object matching "
                    "the required coding-action schema. Do not use Markdown "
                    "fences, comments, or explanatory text. Do not perform or "
                    "claim any action that has not been executed. This is the "
                    "single permitted format-repair attempt."
                )
                output = self._generate_with_failover(
                    repair_prompt,
                    runtime_context,
                )
                runtime_metadata["completion_status"] = "completed"
                self._check_cancelled("G3_EXECUTION")
                self._sync_runtime_metadata(
                    runtime_context,
                    agent_run,
                    run_record,
                    runtime_metadata,
                )
                self._transition_run(
                    session,
                    agent_run,
                    run_record,
                    AgentRunState.APPLYING_PATCH,
                )

                runtime_metadata["coding_action_stage"] = "parse"
                runtime_metadata["coding_action_response_length"] = len(output)
                runtime_metadata["coding_action_response_sha256"] = hashlib.sha256(
                    output.encode("utf-8")
                ).hexdigest()

                try:
                    plan = protocol.parse(output)
                except CodingActionError as retry_error:
                    runtime_metadata["coding_action_error_classification"] = (
                        type(retry_error).__name__
                    )
                    runtime_metadata["coding_action_error_message"] = redact_secrets(
                        str(retry_error)
                    )[:500]
                    raise
            except CodingActionError as error:
                runtime_metadata["coding_action_error_classification"] = (
                    type(error).__name__
                )
                runtime_metadata["coding_action_error_message"] = redact_secrets(
                    str(error)
                )[:500]
                raise

            runtime_metadata["coding_action_stage"] = "execute"
            if not plan.actions and not plan.complete:
                raise CodingActionError(
                    "model returned no actions and did not complete the task"
                )
            if action_count + len(plan.actions) > 20:
                raise CodingActionError("coding-action run exceeded its action limit")

            feedback_items: list[dict[str, str]] = []
            for action in plan.actions:
                self._check_cancelled("G3_EXECUTION")
                self._authorize("tool.dispatch", "G3_EXECUTION", checks)
                action_id = uuid.uuid4().hex
                self._emit(
                    "action.started",
                    task_id=run_record.task_id,
                    run_id=run_id,
                    action_id=action_id,
                    source="AI_GENERATED",
                    payload={
                        "tool": action.tool,
                        "path": str(action.arguments.get("path", "")),
                    },
                )
                try:
                    result = protocol.execute(
                        action,
                        workspace=workspace.repository,
                        run_id=run_id,
                        iteration_id=(
                            f"{run_id}-{repair_iteration}-{round_index}"
                        ),
                        passed_gates=frozenset(
                            gate_id
                            for gate_id, is_passed in checks.items()
                            if is_passed is True
                        ),
                    )
                except CodingActionError as error:
                    if self._cancel_requested.is_set():
                        raise AgentRunFailure(
                            "run cancellation was requested",
                            gate_id="G3_EXECUTION",
                            state=AgentRunState.CANCELLED,
                        ) from error
                    runtime_metadata["coding_action_error_classification"] = (
                        type(error).__name__
                    )
                    runtime_metadata["coding_action_error_message"] = redact_secrets(
                        str(error)
                    )[:500]
                    runtime_metadata["agent_execution_status"] = "failed"
                    runtime_metadata["agent_error_classification"] = (
                        type(error).__name__
                    )
                    runtime_metadata["agent_error_message"] = redact_secrets(
                        str(error)
                    )[:500]
                    runtime_metadata["agent_error_stage"] = "execute"
                    action_evidence.append(
                        {
                            "tool": action.tool,
                            "path": str(action.arguments.get("path", "")),
                            "status": "rejected",
                            "error_classification": type(error).__name__,
                        }
                    )
                    self._emit(
                        "action.blocked",
                        task_id=run_record.task_id,
                        run_id=run_id,
                        action_id=action_id,
                        source="AI_GENERATED",
                        payload={
                            "tool": action.tool,
                            "path": str(action.arguments.get("path", "")),
                            "error_classification": type(error).__name__,
                        },
                    )
                    if action.tool in {
                        "create_file",
                        "write_file",
                        "edit_file",
                        "delete_file",
                    }:
                        self._emit(
                            "file.write_rejected",
                            task_id=run_record.task_id,
                            run_id=run_id,
                            action_id=action_id,
                            source="AI_GENERATED",
                            payload={
                                "path": str(action.arguments.get("path", "")),
                                "operation": "rejected",
                                "before_sha256": None,
                                "after_sha256": None,
                                "action_id": action_id,
                                "run_id": run_id,
                            },
                        )
                    raise AgentRunFailure(
                        "coding action failed workspace or policy validation: "
                        f"{redact_secrets(str(error))[:500]}",
                        gate_id="G3_EXECUTION",
                        state=AgentRunState.FAILED,
                    ) from error
                action_evidence.append(
                    {
                        **protocol.evidence_dict(result),
                        "status": "applied",
                    }
                )
                self._emit(
                    "action.completed",
                    task_id=run_record.task_id,
                    run_id=run_id,
                    action_id=action_id,
                    source="AI_GENERATED",
                    payload={
                        "tool": action.tool,
                        "path": result.evidence.path,
                        "status": "applied",
                        "before_sha256": result.evidence.before_sha256 or None,
                        "after_sha256": result.evidence.output_sha256 or None,
                    },
                )
                if action.tool in {"create_file", "write_file", "edit_file"}:
                    file_event_type = (
                        "file.created" if action.tool == "create_file"
                        else "file.modified"
                    )
                    self._emit(
                        file_event_type,
                        task_id=run_record.task_id,
                        run_id=run_id,
                        action_id=action_id,
                        source="AI_GENERATED",
                        payload={
                            "path": result.evidence.path,
                            "operation": (
                                "created"
                                if action.tool == "create_file"
                                else "modified"
                            ),
                            "before_sha256": result.evidence.before_sha256 or None,
                            "after_sha256": result.evidence.output_sha256 or None,
                            "action_id": action_id,
                            "run_id": run_id,
                            "task_id": run_record.task_id,
                            "diff_ref": "actions.json",
                        },
                    )
                feedback_items.append(
                    {
                        "tool": action.tool,
                        "path": result.evidence.path,
                        "sha256": result.evidence.output_sha256,
                        "result": result.output,
                    }
                )
                action_count += 1
                if action.tool in {
                    "write_file",
                    "create_file",
                    "edit_file",
                    "delete_file",
                }:
                    checks["G3_EXECUTION"] = True
                self._check_cancelled("G3_EXECUTION")

            if plan.complete:
                runtime_metadata["coding_action_stage"] = "completed"
                runtime_metadata["completion_status"] = "completed"
                runtime_metadata["ended_at"] = datetime.now(UTC).isoformat()
                return

            if not feedback_items:
                raise CodingActionError(
                    "model requested another action round without tool results"
                )
            if round_index == 4:
                raise CodingActionError("coding-action round limit was reached")
            feedback = json.dumps(feedback_items, ensure_ascii=True)
            if len(feedback) > 24_000:
                feedback = feedback[:24_000] + " [tool output truncated]"
            current_prompt = (
                prompt
                + "\n\nResults from the previous authorized workspace actions:\n"
                + feedback
                + "\nContinue using the required JSON action format."
            )

    def _generate_with_failover(
        self,
        prompt: str,
        context: RuntimeExecutionContext,
    ) -> str:
        retries = 0
        while True:
            identity = context.runtime.identify()
            node_id = (
                context.selection.node_id
                if context.selection is not None
                else str(
                    identity.get("node_id")
                    or f"{identity.get('type', 'runtime')}:unidentified"
                )
            )
            attempt: dict[str, Any] = {
                "node_id": node_id,
                "status": "running",
            }
            if context.selection is not None:
                attempt["selection"] = context.selection.to_evidence()
            context.attempts.append(attempt)
            try:
                output = context.runtime.generate(prompt)
                attempt["status"] = "completed"
                attempt["execution"] = self._runtime_attempt_metadata(
                    context.runtime
                )
                return output
            except (httpx.HTTPError, RuntimeError, ValueError) as error:
                attempt["status"] = "error"
                attempt["error_classification"] = type(error).__name__
                attempt["execution"] = self._runtime_attempt_metadata(
                    context.runtime
                )
                if (
                    context.scheduler is None
                    or context.requirements.node_id is not None
                    or retries >= self.iteration_config.runtime_retry
                ):
                    raise
                context.excluded_node_ids.add(node_id)
                retries += 1
                context.selection = context.scheduler.select(
                    context.requirements,
                    exclude_node_ids=frozenset(context.excluded_node_ids),
                )
                context.runtime = context.selection.runtime

    @staticmethod
    def _runtime_attempt_metadata(runtime: ModelRuntime) -> dict[str, Any]:
        metadata = getattr(runtime, "last_execution_metadata", None)
        if not isinstance(metadata, dict):
            return {}
        allowed = {
            "runtime_type",
            "node_id",
            "model",
            "request_id",
            "job_id",
            "transport",
            "stream",
            "mock",
            "inference_backend",
            "started_at",
            "ended_at",
            "duration_ms",
            "completion_status",
            "error_classification",
            "token_usage",
        }
        return {key: metadata[key] for key in allowed if key in metadata}

    @staticmethod
    def _sync_runtime_metadata(
        context: RuntimeExecutionContext,
        agent_run: AgentRun,
        run_record: RunRecord,
        runtime_metadata: dict[str, Any],
    ) -> None:
        identity = context.runtime.identify()
        runtime_id = (
            f"{identity.get('type', 'runtime')}:"
            f"{identity.get('model', 'unknown')}"
        )
        agent_run.runtime_id = runtime_id
        run_record.runtime_id = runtime_id
        runtime_metadata.update(
            {
                "runtime_type": identity.get("type"),
                "node_id": (
                    context.selection.node_id
                    if context.selection is not None
                    else identity.get("node_id")
                ),
                "endpoint": identity.get("endpoint"),
                "model": identity.get("model"),
                "transport": identity.get("transport"),
                "stream": identity.get("stream"),
                "mock": (
                    identity.get("mock")
                    if identity.get("mock") is not None
                    else (
                        context.selection.metrics.mock
                        if context.selection is not None
                        else None
                    )
                ),
                "inference_backend": (
                    identity.get("backend")
                    or (
                        context.selection.metrics.inference_backend
                        if context.selection is not None
                        else None
                    )
                ),
                "runtime_attempts": context.attempts,
            }
        )
        if context.selection is not None:
            runtime_metadata["runtime_selection"] = (
                context.selection.to_evidence()
            )

    def collect_changes(self, workspace: Workspace) -> GitEvidence:
        return GitEvidenceCollector(workspace.repository).collect(workspace.initial_head)

    def run_tests(self, workspace: Workspace) -> TestEvidence:
        return self.test_runner.run(workspace.repository)

    def collect_evidence(
        self, session: Session, result: AgentRunResult
    ) -> dict[str, Any]:
        record = session.execute(
            select(EvidenceRecord).where(EvidenceRecord.run_id == result.run_id)
        ).scalar_one()
        payload = json.loads(record.metadata_json)
        if not isinstance(payload, dict):
            raise ValueError("persisted AgentRun evidence is not a JSON object")
        run_record = session.get(RunRecord, result.run_id)
        task_record = session.get(TaskRecord, record.task_id)
        if (
            run_record is None
            or task_record is None
            or record.type != "execution"
            or record.run_id != result.run_id
            or record.producer != run_record.agent_id
            or run_record.task_id != record.task_id
            or run_record.status != result.state.value
            or record.result != result.gate_decision
            or payload != result.evidence
            or run_record.evidence_json != record.metadata_json
            or payload.get("gate_decision") != result.gate_decision
        ):
            raise ValueError("AgentRun and persisted execution evidence do not match")
        if result.gate_decision == GateDecision.PASS.value:
            gate_records = session.scalars(
                select(GateRecord).where(GateRecord.run_id == result.run_id)
            ).all()
            if (
                task_record.status != TaskStatus.PASS.value
                or run_record.status != AgentRunState.COMPLETED.value
                or tuple(sorted(gate_record.id.split(":", 1)[-1] for gate_record in gate_records))
                != tuple(sorted(GateEngine.REQUIRED_GATES))
                or any(
                    gate_record.decision != GateStatus.PASS.value
                    for gate_record in gate_records
                )
                or payload.get("test_exit_code") != 0
                or payload.get("commit_created") is not True
                or payload.get("final_commit") != run_record.final_commit
                or not record.verification_digest
                or payload.get("verification_digest") != record.verification_digest
                or not record.approval_signature
            ):
                raise ValueError("PASS evidence is missing a verified Gate or Git result")
        return payload

    def finalize_run(self, session: Session, run_id: str) -> RunRecord:
        run_record = session.get(RunRecord, run_id)
        if run_record is None or run_record.ended_at is None:
            raise ValueError("AgentRun has not been finalized")
        return run_record

    def stop(self) -> None:
        self._active_runtime = None
        self.runtime.shutdown()

    @staticmethod
    def _transition_run(
        session: Session,
        agent_run: AgentRun,
        record: RunRecord,
        next_state: AgentRunState,
    ) -> None:
        ExecutionLifecycle.transition_run(session, agent_run, record, next_state)

    @staticmethod
    def _transition_task_record(
        task_record: TaskRecord, next_status: TaskStatus
    ) -> None:
        ExecutionLifecycle.transition_task(task_record, next_status)

    def _emit(
        self,
        event_type: str,
        *,
        task_id: str | None = None,
        run_id: str | None = None,
        action_id: str | None = None,
        source: str = "AUTOMATED_SCRIPT",
        payload: dict[str, Any] | None = None,
    ) -> None:
        self._events.append(
            event_type=event_type,
            task_id=task_id,
            run_id=run_id,
            action_id=action_id,
            source=source,
            payload=payload or {},
        )

    def _authorize(
        self,
        action: str,
        gate_id: str,
        checks: dict[str, bool | None | GateStatus],
    ) -> None:
        passed_gates = {
            check_id for check_id, passed in checks.items() if passed is True
        }
        result = self.policy_engine.evaluate(
            action,
            capabilities=self.capabilities(),
            passed_gates=passed_gates,
        )
        if not result.allowed:
            raise AgentRunFailure(
                f"policy denied action '{action}': {result.reason}",
                gate_id=gate_id,
            )
