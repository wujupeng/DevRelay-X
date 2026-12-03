import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import certifi
import yaml
from typer.testing import CliRunner

import drx.cli.main as cli
from drx.runtime.types import GenerationResult, RuntimeMetrics

runner = CliRunner()


class CliRuntime:
    def __init__(self) -> None:
        self.last_execution_metadata: dict[str, Any] = {}
        self.closed = False

    def identify(self) -> dict[str, Any]:
        return {
            "type": "remote_gpu",
            "node_id": "Node-002",
            "endpoint": "https://192.168.2.2:8765",
            "model": "qwen2.5-coder:3b",
            "mock": True,
            "backend": "mock",
            "transport": "https",
            "stream": "sse",
            "token": "must-not-be-displayed",
        }

    def capabilities(self) -> list[str]:
        return ["text-generation", "streaming"]

    def health_check(self) -> bool:
        return True

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "mock-only-v1", "mock": True, "backend": "mock"}]

    def metrics(self) -> RuntimeMetrics:
        return RuntimeMetrics(
            model_inventory=("mock-only-v1",),
            mock=True,
            inference_backend="mock",
            source="test-runtime",
        )

    def generate(self, prompt: str) -> str:
        self.last_execution_metadata = {
            **self.identify(),
            "request_id": "isolated-request-id",
            "completion_status": "completed",
        }
        return "this generated output must not be printed"

    def stream_generate(
        self,
        prompt: str,
        *,
        timeout_seconds: float | None = None,
    ) -> Iterator[str]:
        yield self.generate(prompt)

    def stream(self, prompt: str) -> Iterator[str]:
        yield from self.stream_generate(prompt)

    def cancel(self, request_id: str | None = None) -> bool:
        return False

    def estimate_capability(self, task: str) -> dict[str, Any]:
        return {}

    def shutdown(self) -> None:
        self.closed = True

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict] | None = None,
        *,
        history: Any = None,
    ) -> GenerationResult:
        return GenerationResult(content=self.generate(prompt))


def write_local_config(path: Path) -> None:
    path.write_text(
        yaml.safe_dump(
            {
                "agent": {"id": "agent", "name": "Agent"},
                "runtime": {
                    "type": "http_compatible",
                    "endpoint": "http://127.0.0.1:8080/v1/chat/completions",
                    "model": "local-model",
                },
            }
        ),
        encoding="utf-8",
    )


def test_init_generates_remote_gpu_config_without_credentials(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(cli, "create_database", lambda: None)
    config_path = tmp_path / ".drx" / "config.yaml"
    result = runner.invoke(
        cli.app,
        [
            "init",
            "--runtime-type",
            "remote_gpu",
            "--config",
            str(config_path),
        ],
    )
    assert result.exit_code == 0, result.output
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert config["runtime"]["type"] == "remote_gpu"
    assert config["runtime"]["endpoint"] == "https://192.168.2.2:8765"
    assert config["runtime"]["model"] == "qwen2.5-coder:3b"
    assert config["runtime"]["token_env_var"] == "DRX_REMOTE_GPU_TOKEN"
    assert "token" not in config["runtime"]


def test_init_generates_loopback_only_local_gpu_config(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(cli, "create_database", lambda: None)
    config_path = tmp_path / ".drx" / "config.yaml"
    result = runner.invoke(
        cli.app,
        [
            "init",
            "--runtime-type",
            "local_gpu",
            "--config",
            str(config_path),
        ],
    )
    assert result.exit_code == 0, result.output
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert config["runtime"]["type"] == "local_gpu"
    assert config["runtime"]["endpoint"] == "http://127.0.0.1:11434"
    assert config["runtime"]["model"] == "qwen2.5-coder:3b"


def test_config_validate_reports_only_nonsecret_remote_settings(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    write_local_config(config_path)
    result = runner.invoke(cli.app, ["config", "validate", "--config", str(config_path)])
    assert result.exit_code == 0, result.output
    output = json.loads(result.output)
    assert output["valid"] is True
    assert output["runtime"] == "http_compatible"
    assert "token_env_var" not in output


def test_config_validate_reports_effective_runtime_node_id(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "agent": {"id": "agent", "name": "Agent"},
                "runtime": {
                    "type": "http_compatible",
                    "endpoint": "http://127.0.0.1:8080/v1/chat/completions",
                    "model": "local-model",
                },
                "runtime_nodes": [
                    {
                        "type": "local_gpu",
                        "node_id": "workstation-gpu",
                        "endpoint": "http://127.0.0.1:11434",
                        "model": "qwen2.5-coder:3b",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(cli.app, ["config", "validate", "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    output = json.loads(result.output)
    assert output["runtime_nodes"][0]["node_id"] == "workstation-gpu"


def test_config_validate_checks_remote_ca_without_connecting(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "agent": {"id": "agent", "name": "Agent"},
                "runtime": {
                    "type": "remote_gpu",
                    "endpoint": "https://192.168.2.2:8765",
                    "model": "qwen2.5-coder:3b",
                    "ca_bundle_file": certifi.where(),
                    "token_env_var": "DRX_REMOTE_GPU_TOKEN",
                },
            }
        ),
        encoding="utf-8",
    )
    result = runner.invoke(cli.app, ["config", "validate", "--config", str(config_path)])
    assert result.exit_code == 0, result.output
    output = json.loads(result.output)
    assert output["valid"] is True
    assert output["runtime"] == "remote_gpu"
    assert output["tls"] == "verified"
    assert output["token_env_var"] == "DRX_REMOTE_GPU_TOKEN"


def test_runtime_cli_reports_transport_and_does_not_print_generation_output(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config_path = tmp_path / "config.yaml"
    write_local_config(config_path)
    runtime = CliRuntime()
    monkeypatch.setattr(cli, "_create_runtime", lambda _config: runtime)

    listing = runner.invoke(cli.app, ["runtime", "list", "--config", str(config_path)])
    assert listing.exit_code == 0, listing.output
    listing_data = json.loads(listing.output)
    assert listing_data["type"] == "remote_gpu"
    assert listing_data["node_id"] == "Node-002"
    assert listing_data["mock"] is True
    assert listing_data["backend"] == "mock"
    assert listing_data["transport"] == "https"
    assert listing_data["stream"] == "sse"

    health = runner.invoke(
        cli.app,
        ["runtime", "health", "--config", str(config_path)],
    )
    assert health.exit_code == 0, health.output
    assert json.loads(health.output)["status"] == "available"

    models = runner.invoke(
        cli.app,
        ["runtime", "models", "--config", str(config_path)],
    )
    assert models.exit_code == 0, models.output
    assert json.loads(models.output)["models"][0]["id"] == "mock-only-v1"

    test_result = runner.invoke(
        cli.app,
        ["runtime", "test", "--config", str(config_path)],
    )
    assert test_result.exit_code == 0, test_result.output
    assert "this generated output must not be printed" not in test_result.output
    assert "isolated-request-id" in test_result.output


def test_runtime_metrics_cli_reports_metadata_without_credentials(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config_path = tmp_path / "config.yaml"
    write_local_config(config_path)
    runtime = CliRuntime()
    monkeypatch.setattr(cli, "_create_runtime", lambda _config: runtime)

    result = runner.invoke(
        cli.app,
        ["runtime", "metrics", "--config", str(config_path)],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["metrics"]["mock"] is True
    assert payload["metrics"]["inference_backend"] == "mock"
    assert "must-not-be-displayed" not in result.output


def test_agent_run_passes_configured_iteration_settings(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config_path = tmp_path / "config.yaml"
    write_local_config(config_path)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["iteration"] = {"enabled": True, "max_iterations": 3}
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    captured: dict[str, Any] = {}

    class SessionStub:
        def __enter__(self) -> "SessionStub":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    class AgentStub:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        def execute(self, *_args: object, **_kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(
                run_id="run-id",
                state=SimpleNamespace(value="completed"),
                gate_decision="pass",
                evidence={},
            )

        def stop(self) -> None:
            return None

    from drx.runtime.factory import RuntimeFactory

    monkeypatch.setattr(cli, "create_database", lambda: None)
    monkeypatch.setattr(cli, "SessionLocal", lambda: SessionStub())
    monkeypatch.setattr(cli, "_control_repository_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "LocalCodingAgent", AgentStub)
    monkeypatch.setattr(
        RuntimeFactory,
        "create_scheduler",
        lambda *_args, **_kwargs: CliRuntime(),
    )

    result = runner.invoke(
        cli.app,
        ["agent", "run", "task-id", "--config", str(config_path)],
    )

    assert result.exit_code == 0, result.output
    assert captured["iteration_config"].enabled is True
    assert captured["iteration_config"].max_iterations == 3


def test_agent_run_coding_loop_uses_generic_configured_runtime(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config_path = tmp_path / "config.yaml"
    write_local_config(config_path)
    captured: dict[str, Any] = {}

    class SessionStub:
        def __enter__(self) -> "SessionStub":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    class AgentStub:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        def execute(self, *_args: object, **_kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(
                run_id="run-id",
                state=SimpleNamespace(value="completed"),
                gate_decision="pass",
                evidence={},
            )

        def stop(self) -> None:
            return None

    from drx.runtime.factory import RuntimeFactory

    monkeypatch.setattr(cli, "create_database", lambda: None)
    monkeypatch.setattr(cli, "SessionLocal", lambda: SessionStub())
    monkeypatch.setattr(cli, "_control_repository_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "LocalCodingAgent", AgentStub)
    monkeypatch.setattr(
        RuntimeFactory,
        "create_scheduler",
        lambda *_args, **_kwargs: CliRuntime(),
    )

    result = runner.invoke(
        cli.app,
        ["agent", "run", "task-id", "--config", str(config_path), "--coding-loop"],
    )

    assert result.exit_code == 0, result.output
    assert captured["structured_actions"] is True
    assert captured["runtime_requirements"].model == "local-model"
    assert captured["runtime_requirements"].node_id is None
    assert captured["runtime_requirements"].endpoint is None
    assert captured["iteration_config"].enabled is True
    assert captured["iteration_config"].max_iterations == 5


def test_agent_capabilities_allow_configured_iteration_retry(
    tmp_path: Path,
) -> None:
    agent = cli.LocalCodingAgent(
        agent_id="agent",
        name="Agent",
        runtime=CliRuntime(),
        workspace_manager=cli.WorkspaceManager(
            tmp_path / "workspaces",
            control_repository=tmp_path / "control",
        ),
    )
    policy = cli.PolicyEngine(allowed_actions=cli.PolicyEngine.REGISTERED_ACTIONS)

    result = policy.evaluate(
        "iteration.retry",
        capabilities=agent.capabilities(),
        passed_gates={"G3_EXECUTION"},
    )

    assert result.allowed is True
    assert {
        "tool-file-delete",
        "tool-list-files",
        "tool-run-test",
        "tool-git-status",
        "tool-git-diff",
    }.issubset(set(agent.capabilities().ids()))
