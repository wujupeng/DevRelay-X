import json
import signal
import ssl
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
import yaml
from pydantic import ValidationError
from sqlalchemy import select

from drx import __version__
from drx.agent.config import AppConfig, load_config
from drx.agent.local import LocalCodingAgent
from drx.deployment.readiness import ModelMemoryProfile, create_readiness_report
from drx.hardware import discover_node_hardware
from drx.models.agent import AgentRecord
from drx.models.evidence import EvidenceRecord
from drx.models.gate import GateRecord
from drx.models.node import NodeEvidenceRecord, NodeRecord
from drx.models.project import ProjectRecord
from drx.models.requirement import RequirementRecord
from drx.models.run import RunRecord
from drx.models.task import TaskRecord
from drx.policy.engine import PolicyEngine
from drx.runtime.config import RuntimeConfig, resolve_runtime_node_id
from drx.runtime.interface import ModelRuntime
from drx.runtime.scheduler import RuntimeRequirements
from drx.storage.database import SessionLocal, create_database
from drx.workspace.manager import WorkspaceManager

app = typer.Typer(help="DevRelay-X command line")
node_app = typer.Typer(help="Local node discovery and health")
runtime_app = typer.Typer(help="Configured model runtimes")
config_app = typer.Typer(help="Configuration validation")
agent_app = typer.Typer(help="Local coding agents")
task_app = typer.Typer(help="Task management")
run_app = typer.Typer(help="AgentRun inspection")
gate_app = typer.Typer(help="Gate decisions")

app.add_typer(node_app, name="node")
app.add_typer(runtime_app, name="runtime")
app.add_typer(config_app, name="config")
app.add_typer(agent_app, name="agent")
app.add_typer(task_app, name="task")
app.add_typer(run_app, name="run")
app.add_typer(gate_app, name="gate")


@app.command()
def init(
    runtime_type: Annotated[
        Literal["http_compatible", "local_gpu", "remote_gpu"],
        typer.Option("--runtime-type"),
    ] = "http_compatible",
    config_path: Annotated[Path, typer.Option("--config")] = Path(".drx/config.yaml"),
) -> None:
    """Initialize the local database and a configuration template if absent."""
    create_database()
    if not config_path.exists():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        if runtime_type == "remote_gpu":
            template = {
                "agent": {"id": "local-agent-001", "name": "Local Coding Agent"},
                "runtime": {
                    "type": "remote_gpu",
                    "endpoint": "https://192.168.2.2:8765",
                    "model": "qwen2.5-coder:3b",
                    "timeout_seconds": 120,
                    "max_tokens": 4096,
                    "temperature": 0.1,
                    "ca_bundle_file": "~/.devrelay-x/trusted-ca.pem",
                    "token_env_var": "DRX_REMOTE_GPU_TOKEN",
                    "expected_node_id": "Node-002",
                    "fallback_on_remote_failure": "fail",
                },
                "workspace": {
                    "root": "~/.devrelay-x/workspaces",
                    "allow_control_repository": False,
                },
                "test": {"framework": "auto", "timeout_seconds": 600},
                "security": {
                    "allow_local_commit": True,
                    "allow_remote_push": False,
                },
            }
        elif runtime_type == "local_gpu":
            template = {
                "agent": {"id": "local-agent-001", "name": "Local Coding Agent"},
                "runtime": {
                    "type": "local_gpu",
                    "node_id": "local-gpu",
                    "endpoint": "http://127.0.0.1:11434",
                    "model": "qwen2.5-coder:3b",
                    "timeout_seconds": 120,
                    "max_tokens": 4096,
                    "temperature": 0.1,
                },
                "workspace": {
                    "root": "~/.devrelay-x/workspaces",
                    "allow_control_repository": False,
                },
                "test": {"framework": "auto", "timeout_seconds": 600},
                "security": {
                    "allow_local_commit": True,
                    "allow_remote_push": False,
                },
            }
        else:
            template = {
                "agent": {"id": "local-agent-001", "name": "Local Coding Agent"},
                "runtime": {
                    "type": "http_compatible",
                    "endpoint": "http://127.0.0.1:8080/v1/chat/completions",
                    "model": "SET_YOUR_LOCAL_MODEL_ID",
                    "timeout_seconds": 120,
                    "max_tokens": 4096,
                    "temperature": 0.1,
                },
                "workspace": {
                    "root": "~/.devrelay-x/workspaces",
                    "allow_control_repository": False,
                },
                "test": {"framework": "auto", "timeout_seconds": 600},
                "security": {
                    "allow_local_commit": True,
                    "allow_remote_push": False,
                },
            }
        config_path.write_text(
            yaml.safe_dump(template, sort_keys=False),
            encoding="utf-8",
        )
    typer.echo("Initialized DevRelay-X at .drx/devrelay.sqlite")


@app.command()
def status() -> None:
    """Show the current local control-plane status."""
    database = Path(".drx/devrelay.sqlite")
    state = "initialized" if database.exists() else "not initialized"
    typer.echo(f"DevRelay-X v{__version__}: {state}")


@node_app.command("list")
def node_list() -> None:
    """Discover this node and persist a hardware evidence snapshot."""
    create_database()
    payload = discover_node_hardware()
    captured_at = datetime.now(UTC)
    with SessionLocal() as session:
        node = session.get(NodeRecord, "Node-001")
        if node is None:
            session.add(NodeRecord(id="Node-001", name="Local Node"))
        session.add(
            NodeEvidenceRecord(
                id=uuid.uuid4().hex,
                node_id="Node-001",
                captured_at=captured_at,
                payload_json=json.dumps(payload, ensure_ascii=True),
            )
        )
        session.commit()
    typer.echo(json.dumps({"node_id": "Node-001", **payload}, indent=2))


@node_app.command("health")
def node_health() -> None:
    """Report local hardware discovery status."""
    payload = discover_node_hardware()
    typer.echo(
        json.dumps(
            {
                "node_id": "Node-001",
                "status": "available",
                "gpu_available": payload["gpu"]["available"],
            },
            indent=2,
        )
    )


@node_app.command("readiness")
def node_readiness(
    node_id: Annotated[str, typer.Option("--node-id")] = "unassigned",
    config_path: Annotated[Path | None, typer.Option("--config")] = None,
    model_profile_path: Annotated[
        Path | None, typer.Option("--model-profile")
    ] = None,
    workspace_root: Annotated[Path | None, typer.Option("--workspace-root")] = None,
    control_repository: Annotated[
        Path | None, typer.Option("--control-repository")
    ] = None,
    output_path: Annotated[Path | None, typer.Option("--output")] = None,
    minimum_ram_gib: Annotated[
        float | None, typer.Option("--minimum-ram-gib", min=0)
    ] = None,
    minimum_disk_gib: Annotated[
        float | None, typer.Option("--minimum-disk-gib", min=0)
    ] = None,
) -> None:
    """Create a read-only readiness report; never installs or starts services."""
    app_config = None
    if config_path is not None:
        try:
            app_config = load_config(config_path)
        except (OSError, ValueError, ValidationError, yaml.YAMLError) as error:
            raise typer.BadParameter("application configuration is invalid") from error
    if workspace_root is None and app_config is not None:
        workspace_root = app_config.workspace.root

    profile = None
    if model_profile_path is not None:
        try:
            raw_profile = yaml.safe_load(
                model_profile_path.read_text(encoding="utf-8")
            )
            profile = ModelMemoryProfile.model_validate(raw_profile)
        except (OSError, yaml.YAMLError, ValidationError) as error:
            raise typer.BadParameter("model profile is missing or invalid") from error

    report = create_readiness_report(
        node_id=node_id,
        workspace_root=workspace_root,
        control_repository=control_repository or Path.cwd(),
        model_profile=profile,
        runtime_configured=app_config is not None,
        config_path=config_path,
        minimum_ram_bytes=(
            round(minimum_ram_gib * 1024**3)
            if minimum_ram_gib is not None
            else None
        ),
        minimum_disk_bytes=(
            round(minimum_disk_gib * 1024**3)
            if minimum_disk_gib is not None
            else None
        ),
    )
    serialized = json.dumps(report, indent=2, ensure_ascii=True)
    if output_path is None:
        typer.echo(serialized)
        return
    try:
        with output_path.open("x", encoding="utf-8") as evidence_file:
            evidence_file.write(serialized + "\n")
    except OSError as error:
        raise typer.BadParameter(f"cannot create readiness evidence file: {output_path}") from error
    typer.echo(
        f"Readiness evidence saved to {output_path} "
        f"(sha256: {report['evidence_sha256']})"
    )


@runtime_app.command("list")
def runtime_list(
    config_path: Annotated[Path, typer.Option("--config")] = Path(".drx/config.yaml"),
) -> None:
    """Show configured runtime, node, endpoint, model, and transport metadata."""
    config = load_config(config_path)
    runtimes = _create_configured_runtimes(config)
    try:
        identities = [_runtime_info(runtime) for runtime in runtimes]
    finally:
        for runtime in runtimes:
            runtime.shutdown()
    typer.echo(json.dumps(identities[0] if len(identities) == 1 else identities, indent=2))


@runtime_app.command("health")
def runtime_health(
    config_path: Annotated[Path, typer.Option("--config")] = Path(".drx/config.yaml"),
) -> None:
    """Check the configured runtime and its remote node health."""
    config = load_config(config_path)
    runtimes = _create_configured_runtimes(config)
    try:
        statuses = []
        for runtime in runtimes:
            available = runtime.health_check()
            identity = (
                _runtime_info(runtime)
                if available
                else _safe_runtime_fields(runtime.identify())
            )
            statuses.append(
                {
                    **identity,
                    "status": "available" if available else "unavailable",
                }
            )
    finally:
        for runtime in runtimes:
            runtime.shutdown()
    typer.echo(json.dumps(statuses[0] if len(statuses) == 1 else statuses, indent=2))
    if not any(item["status"] == "available" for item in statuses):
        raise typer.Exit(code=1)


@runtime_app.command("models")
def runtime_models(
    config_path: Annotated[Path, typer.Option("--config")] = Path(".drx/config.yaml"),
) -> None:
    """List models reported by the configured runtime."""
    config = load_config(config_path)
    runtimes = _create_configured_runtimes(config)
    try:
        results = [
            {**_runtime_info(runtime), "models": runtime.list_models()}
            for runtime in runtimes
        ]
    finally:
        for runtime in runtimes:
            runtime.shutdown()
    typer.echo(json.dumps(results[0] if len(results) == 1 else results, indent=2))


@runtime_app.command("metrics")
def runtime_metrics(
    config_path: Annotated[Path, typer.Option("--config")] = Path(".drx/config.yaml"),
) -> None:
    """Report observed runtime, model, and GPU resource metrics."""
    config = load_config(config_path)
    runtimes = _create_configured_runtimes(config)
    try:
        results = [
            {
                **_safe_runtime_fields(runtime.identify()),
                "metrics": runtime.metrics().to_dict(),
            }
            for runtime in runtimes
        ]
    finally:
        for runtime in runtimes:
            runtime.shutdown()
    typer.echo(json.dumps(results[0] if len(results) == 1 else results, indent=2))


@runtime_app.command("test")
def runtime_test(
    config_path: Annotated[Path, typer.Option("--config")] = Path(".drx/config.yaml"),
) -> None:
    """Run a bounded synthetic generation and report safe execution metadata."""
    config = load_config(config_path)
    runtime = _create_runtime(config.runtime)
    try:
        runtime.generate("Reply with the single word OK.")
        metadata = getattr(runtime, "last_execution_metadata", None)
        if not isinstance(metadata, dict):
            metadata = {
                "runtime_type": config.runtime.type,
                "model": config.runtime.model,
                "endpoint": config.runtime.endpoint,
                "transport": "https" if config.runtime.type == "remote_gpu" else "http",
                "stream": "sse",
                "mock": None,
                "completion_status": "completed",
            }
        typer.echo(
            json.dumps(
                {**_runtime_info(runtime), **_safe_runtime_fields(metadata)},
                indent=2,
            )
        )
    finally:
        runtime.shutdown()


@config_app.command("validate")
def config_validate(
    config_path: Annotated[Path, typer.Option("--config")] = Path(".drx/config.yaml"),
) -> None:
    """Validate application and remote TLS configuration without connecting."""
    try:
        config = load_config(config_path)
        runtime = config.runtime
        configured_runtimes = [runtime, *config.runtime_nodes]
        for configured_runtime in configured_runtimes:
            if configured_runtime.type == "remote_gpu":
                if configured_runtime.ca_bundle_file is None:
                    raise ValueError("remote_gpu requires a trusted CA bundle")
                ssl.create_default_context(
                    cafile=str(configured_runtime.ca_bundle_file)
                )
        output = {
            "valid": True,
            "runtime": runtime.type,
            "endpoint": runtime.endpoint,
            "model": runtime.model,
            "tls": "verified" if runtime.type == "remote_gpu" else "not_applicable",
            "runtime_nodes": [
                {
                    "type": node.type,
                    "node_id": resolve_runtime_node_id(node),
                    "endpoint": node.endpoint,
                    "model": node.model,
                    "tls": "verified" if node.type == "remote_gpu" else "not_applicable",
                }
                for node in config.runtime_nodes
            ],
        }
        if runtime.type == "remote_gpu":
            output["token_env_var"] = runtime.token_env_var
    except (OSError, ValueError, ValidationError, yaml.YAMLError) as error:
        raise typer.BadParameter("configuration or trusted TLS CA is invalid") from error
    typer.echo(json.dumps(output, indent=2))


def _create_runtime(runtime_config: RuntimeConfig) -> ModelRuntime:
    from drx.runtime.factory import RuntimeFactory

    create_database()
    return RuntimeFactory.create(runtime_config)


def _create_configured_runtimes(config: AppConfig) -> list[ModelRuntime]:
    from drx.runtime.factory import RuntimeFactory

    create_database()
    runtimes = [_create_runtime(config.runtime)]
    try:
        for runtime_config in config.runtime_nodes:
            runtimes.append(RuntimeFactory.create(runtime_config))
    except (OSError, RuntimeError, ValueError):
        for runtime in runtimes:
            runtime.shutdown()
        raise
    return runtimes


def _runtime_info(runtime: ModelRuntime) -> dict[str, Any]:
    identity = runtime.identify()
    details = getattr(runtime, "get_runtime_details", None)
    if callable(details):
        identity.update(details())
    return _safe_runtime_fields(identity)


def _safe_runtime_fields(payload: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "type",
        "runtime_type",
        "node_id",
        "endpoint",
        "model",
        "mock",
        "backend",
        "transport",
        "stream",
        "request_id",
        "completion_status",
        "error_classification",
        "token_usage",
        "started_at",
        "ended_at",
    }
    return {key: value for key, value in payload.items() if key in allowed}


@agent_app.command("list")
def agent_list() -> None:
    """List registered Agent identities."""
    create_database()
    with SessionLocal() as session:
        agents = session.scalars(select(AgentRecord).order_by(AgentRecord.id)).all()
    typer.echo(json.dumps([{"id": agent.id, "name": agent.name} for agent in agents], indent=2))


@agent_app.command("run")
def agent_run(
    task_id: str,
    branch: Annotated[str | None, typer.Option("--branch")] = None,
    config_path: Annotated[Path, typer.Option("--config")] = Path(".drx/config.yaml"),
    runtime_mode: Annotated[str | None, typer.Option("--runtime")] = None,
    remote_config_path: Annotated[Path | None, typer.Option("--remote-config")] = None,
    max_iterations: Annotated[int | None, typer.Option("--max-iterations")] = None,
    tools: Annotated[str | None, typer.Option("--tools")] = None,
    memory: Annotated[str | None, typer.Option("--memory")] = None,
    model: Annotated[str | None, typer.Option("--model")] = None,
    require_gpu: Annotated[bool, typer.Option("--require-gpu")] = False,
    min_vram_gib: Annotated[float, typer.Option("--min-vram-gib", min=0)] = 0,
    context_tokens: Annotated[int, typer.Option("--context-tokens", min=0)] = 0,
    max_latency_ms: Annotated[
        float | None, typer.Option("--max-latency-ms", min=0)
    ] = None,
    runtime_priority: Annotated[
        int, typer.Option("--runtime-priority", min=-10, max=10)
    ] = 0,
    coding_loop: Annotated[
        bool, typer.Option("--coding-loop")
    ] = False,
    production_a400: Annotated[
        bool, typer.Option("--production-a400")
    ] = False,
) -> None:
    """Run a task in an isolated workspace; --coding-loop enables structured edits."""
    create_database()
    config = load_config(config_path)
    if coding_loop and production_a400:
        raise typer.BadParameter(
            "choose --coding-loop or --production-a400, not both"
        )
    structured_coding = coding_loop or production_a400
    if structured_coding and max_iterations is not None and not 1 <= max_iterations <= 5:
        raise typer.BadParameter(
            "structured coding runs allow one to five repair iterations"
        )
    if structured_coding and tools == "enabled":
        raise typer.BadParameter(
            "structured coding runs do not expose general-purpose tools"
        )
    if structured_coding and not config.security.allow_local_commit:
        raise typer.BadParameter(
            "structured coding runs require local commits for G5 evidence"
        )
    if production_a400:
        expected_model = "qwen2.5-coder:3b"
        if (
            config.runtime.type != "remote_gpu"
            or config.runtime.endpoint.rstrip("/") != "https://192.168.2.2:8765"
            or config.runtime.expected_node_id != "Node-002"
            or config.runtime.model != expected_model
            or config.runtime.fallback_on_remote_failure != "fail"
        ):
            raise typer.BadParameter(
                "--production-a400 requires the configured Node-002 remote_gpu runtime "
                "with qwen2.5-coder:3b and fail-closed remote behavior"
            )
        if model is not None and model != expected_model:
            raise typer.BadParameter(
                "--production-a400 cannot run a model other than qwen2.5-coder:3b"
            )
        if runtime_mode is not None and runtime_mode != "remote_gpu":
            raise typer.BadParameter(
                "--production-a400 cannot override the remote GPU runtime mode"
            )
        if remote_config_path is not None:
            raise typer.BadParameter(
                "--production-a400 uses the trusted CA and token settings in --config"
            )
        if not config.security.allow_local_commit:
            raise typer.BadParameter(
                "--production-a400 requires local workspace commits for G5 evidence"
            )
        iteration_limit = max_iterations if max_iterations is not None else 5
        config = config.model_copy(
            update={
                "runtime": config.runtime.model_copy(
                    update={"max_tokens": 4096}
                ),
                "test": config.test.model_copy(update={"framework": "pytest"}),
                "iteration": config.iteration.model_copy(
                    update={
                        "enabled": True,
                        "max_iterations": iteration_limit,
                    }
                ),
                "runtime_nodes": [],
                "tools": config.tools.model_copy(update={"enabled": False}),
            }
        )
    elif coding_loop:
        iteration_limit = max_iterations if max_iterations is not None else 5
        config = config.model_copy(
            update={
                "iteration": config.iteration.model_copy(
                    update={
                        "enabled": True,
                        "max_iterations": iteration_limit,
                    }
                ),
                "tools": config.tools.model_copy(update={"enabled": False}),
            }
        )
    if runtime_mode is not None:
        config = config.model_copy(
            update={"runtime": config.runtime.model_copy(update={"mode": runtime_mode})}
        )
    if max_iterations is not None:
        config = config.model_copy(
            update={
                "iteration": config.iteration.model_copy(
                    update={"max_iterations": max_iterations, "enabled": True}
                )
            }
        )
    if tools is not None:
        config = config.model_copy(
            update={"tools": config.tools.model_copy(update={"enabled": tools == "enabled"})}
        )
    if memory is not None:
        config = config.model_copy(
            update={
                "memory": config.memory.model_copy(
                    update={"enabled": memory == "enabled"}
                )
            }
        )
    control_root = _control_repository_root()
    from drx.runtime.factory import RuntimeFactory
    remote_config = None
    if remote_config_path is not None:
        from drx.runtime.remote_gpu import load_remote_gpu_config
        remote_config = load_remote_gpu_config(remote_config_path)
    scheduler = RuntimeFactory.create_scheduler(
        (
            [config.runtime]
            if production_a400
            else [config.runtime, *config.runtime_nodes]
        ),
        remote_config=remote_config,
    )
    requirements = RuntimeRequirements(
        model=(
            "qwen2.5-coder:3b"
            if production_a400
            else model or config.runtime.model
        ),
        min_vram_bytes=int(min_vram_gib * 1024**3),
        context_tokens=context_tokens,
        max_latency_ms=max_latency_ms,
        requires_gpu=require_gpu or production_a400,
        priority=runtime_priority,
        node_id=("Node-002" if production_a400 else None),
        runtime_type=("remote_gpu" if production_a400 else None),
        inference_backend=("ollama" if production_a400 else None),
        gpu_model=("RTX A400" if production_a400 else None),
        endpoint=(
            "https://192.168.2.2:8765" if production_a400 else None
        ),
    )
    allowed_actions = (
        frozenset(
            {
                "task.execute",
                "runtime.health_check",
                "runtime.generate",
                "workspace.create",
                "workspace.context.read",
                "tool.dispatch",
                "tests.run",
                "git.collect_evidence",
                "git.commit",
                "iteration.retry",
            }
        )
        if structured_coding
        else PolicyEngine.REGISTERED_ACTIONS
    )
    agent = LocalCodingAgent(
        agent_id=config.agent.id,
        name=config.agent.name,
        runtime=scheduler,
        workspace_manager=WorkspaceManager(
            config.workspace.root,
            control_repository=control_root,
            allow_control_repository=config.workspace.allow_control_repository,
        ),
        allow_local_commit=config.security.allow_local_commit,
        iteration_config=config.iteration,
        test_config=config.test,
        policy_engine=PolicyEngine(allowed_actions=allowed_actions),
        runtime_requirements=requirements,
        structured_actions=structured_coding,
    )
    previous_sigint = None

    def request_agent_cancellation(signal_number: int, frame: object) -> None:
        if signal_number == signal.SIGINT and frame is not None:
            agent.request_cancel()

    try:
        if structured_coding:
            previous_sigint = signal.signal(
                signal.SIGINT,
                request_agent_cancellation,
            )
        with SessionLocal() as session:
            result = agent.execute(session, task_id, branch=branch)
    finally:
        if previous_sigint is not None:
            signal.signal(signal.SIGINT, previous_sigint)
        agent.stop()
    typer.echo(
        json.dumps(
            {
                "run_id": result.run_id,
                "state": result.state.value,
                "gate_decision": result.gate_decision,
                "evidence": result.evidence,
            },
            indent=2,
        )
    )
    if result.gate_decision != "pass":
        raise typer.Exit(code=1)


@task_app.command("create")
def task_create(
    task_id: str,
    project_id: str = typer.Option(..., "--project-id"),
    project_name: str = typer.Option(..., "--project-name"),
    repository: str = typer.Option(..., "--repository"),
    title: str = typer.Option(..., "--title"),
    objective: str = typer.Option(..., "--objective"),
    acceptance_criteria: Annotated[list[str] | None, typer.Option("--acceptance-criterion")] = None,
    decomposable: Annotated[bool, typer.Option("--decomposable")] = False,
) -> None:
    """Create project, requirement, and executable task records."""
    if not acceptance_criteria:
        raise typer.BadParameter("provide at least one --acceptance-criterion")
    create_database()
    requirement_id = uuid.uuid4().hex
    with SessionLocal() as session:
        if session.get(TaskRecord, task_id) is not None:
            raise typer.BadParameter(f"task already exists: {task_id}")
        project = session.get(ProjectRecord, project_id)
        if project is None:
            session.add(
                ProjectRecord(
                    id=project_id,
                    name=project_name,
                    repository=repository,
                    description="",
                )
            )
            session.flush()
        elif project.repository != repository:
            raise typer.BadParameter(
                f"project {project_id} already uses a different repository"
            )
        session.add(
            RequirementRecord(
                id=requirement_id,
                project_id=project_id,
                title=title,
                description=objective,
                status="approved",
            )
        )
        session.add(
            TaskRecord(
                id=task_id,
                requirement_id=requirement_id,
                title=title,
                objective=objective,
                acceptance_criteria_json=json.dumps(acceptance_criteria),
                decomposable=decomposable,
            )
        )
        session.commit()
    typer.echo(f"Created task {task_id}")


@run_app.command("show")
def run_show(run_id: str) -> None:
    """Show the persisted AgentRun state."""
    create_database()
    with SessionLocal() as session:
        record = session.get(RunRecord, run_id)
        if record is None:
            raise typer.BadParameter(f"unknown run: {run_id}")
        payload = {
            "id": record.id,
            "task_id": record.task_id,
            "agent_id": record.agent_id,
            "runtime_id": record.runtime_id,
            "status": record.status,
            "workspace": record.workspace,
            "started_at": record.started_at.isoformat() if record.started_at else None,
            "ended_at": record.ended_at.isoformat() if record.ended_at else None,
            "failure_reason": record.failure_reason,
        }
    typer.echo(json.dumps(payload, indent=2))


@run_app.command("evidence")
def run_evidence(run_id: str) -> None:
    """Show the persisted evidence for an AgentRun."""
    create_database()
    with SessionLocal() as session:
        record = session.scalars(
            select(EvidenceRecord).where(EvidenceRecord.run_id == run_id)
        ).first()
        if record is None:
            raise typer.BadParameter(f"evidence not found for run: {run_id}")
        payload = json.loads(record.metadata_json)
    typer.echo(json.dumps(payload, indent=2))


@run_app.command("merge")
def run_merge(run_id: str) -> None:
    """Merge a completed run's workspace commit back into the source repository."""
    create_database()
    with SessionLocal() as session:
        record = session.get(RunRecord, run_id)
        if record is None:
            raise typer.BadParameter(f"unknown run: {run_id}")
        if record.status != "completed":
            raise typer.BadParameter(f"run is not completed: {record.status}")
        if not record.final_commit:
            raise typer.BadParameter("run has no final commit")
        if not record.workspace:
            raise typer.BadParameter("run has no workspace path")

        task = session.get(TaskRecord, record.task_id)
        if task is None:
            raise typer.BadParameter(f"task not found: {record.task_id}")
        requirement = session.get(RequirementRecord, task.requirement_id)
        if requirement is None:
            raise typer.BadParameter(f"requirement not found: {task.requirement_id}")
        project = session.get(ProjectRecord, requirement.project_id)
        if project is None:
            raise typer.BadParameter(f"project not found: {requirement.project_id}")

        target_repo = Path(project.repository).resolve()
        workspace_repo = Path(record.workspace).resolve()
        final_commit = record.final_commit

    if not target_repo.is_dir():
        raise typer.BadParameter(f"target repository not found: {target_repo}")

    fetch_result = subprocess.run(
        ["git", "fetch", str(workspace_repo), final_commit],
        cwd=target_repo,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if fetch_result.returncode:
        typer.echo(f"git fetch failed: {fetch_result.stderr}", err=True)
        raise typer.Exit(code=1)

    merge_result = subprocess.run(
        ["git", "merge", "FETCH_HEAD", "--no-edit", "--no-ff"],
        cwd=target_repo,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if merge_result.returncode:
        typer.echo(f"git merge failed: {merge_result.stderr}", err=True)
        raise typer.Exit(code=1)

    typer.echo(json.dumps({
        "run_id": run_id,
        "merged_commit": final_commit,
        "target_repository": str(target_repo),
        "merge_output": merge_result.stdout.strip(),
    }, indent=2))


@gate_app.command("show")
def gate_show(run_id: str) -> None:
    """Show Gate Engine results for an AgentRun."""
    create_database()
    with SessionLocal() as session:
        gates = session.scalars(
            select(GateRecord)
            .where(GateRecord.run_id == run_id)
            .order_by(GateRecord.id)
        ).all()
        evidence = session.scalars(
            select(EvidenceRecord).where(EvidenceRecord.run_id == run_id)
        ).first()
    if not gates:
        raise typer.BadParameter(f"gate results not found for run: {run_id}")
    typer.echo(
        json.dumps(
            {
                "run_id": run_id,
                "decision": evidence.result if evidence else "blocked",
                "gates": [
                    {
                        "id": gate.id.rsplit(":", maxsplit=1)[-1],
                        "decision": gate.decision,
                        "reason": gate.reason,
                    }
                    for gate in gates
                ],
            },
            indent=2,
        )
    )


def _control_repository_root() -> Path:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode:
        raise RuntimeError("run `drx agent run` from the DevRelay-X control repository")
    return Path(result.stdout.strip()).resolve()


if __name__ == "__main__":
    app()
