from collections.abc import Iterator
from typing import Any

import pytest

from drx.runtime.scheduler import (
    NoRuntimeAvailableError,
    RuntimeRequirements,
    RuntimeScheduler,
)
from drx.runtime.types import GenerationResult, GpuDeviceMetrics, Message, RuntimeMetrics


class FakeRuntime:
    def __init__(
        self,
        node_id: str,
        *,
        runtime_type: str = "local_gpu",
        model: str = "qwen2.5-coder:3b",
        healthy: bool = True,
        metrics: RuntimeMetrics | None = None,
        endpoint: str = "http://127.0.0.1:11434",
    ) -> None:
        self.node_id = node_id
        self.runtime_type = runtime_type
        self.model = model
        self.healthy = healthy
        self.endpoint = endpoint
        self._metrics = metrics or RuntimeMetrics(
            mock=False,
            inference_backend="ollama",
            model_inventory=(model,),
        )

    def identify(self) -> dict[str, Any]:
        return {
            "type": self.runtime_type,
            "node_id": self.node_id,
            "endpoint": self.endpoint,
            "model": self.model,
            "mock": self._metrics.mock,
            "backend": self._metrics.inference_backend,
            "token": "must-not-enter-evidence",
        }

    def capabilities(self) -> list[str]:
        return ["text-generation"]

    def health_check(self) -> bool:
        return self.healthy

    def list_models(self) -> list[dict[str, str]]:
        return [{"id": self.model}]

    def metrics(self) -> RuntimeMetrics:
        return self._metrics

    def generate(self, prompt: str) -> str:
        return prompt

    def stream_generate(
        self,
        prompt: str,
        *,
        timeout_seconds: float | None = None,
    ) -> Iterator[str]:
        yield prompt

    def stream(self, prompt: str) -> Iterator[str]:
        yield prompt

    def cancel(self, request_id: str | None = None) -> bool:
        return False

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict[str, Any]] | None = None,
        *,
        history: list[Message] | None = None,
    ) -> GenerationResult:
        return GenerationResult(content=prompt)

    def estimate_capability(self, task: str) -> dict[str, Any]:
        return {"estimated_input_characters": len(task)}

    def shutdown(self) -> None:
        return None


def test_scheduler_selects_healthy_gpu_with_required_available_vram() -> None:
    no_gpu = FakeRuntime("http-node", runtime_type="http_compatible")
    gpu = FakeRuntime(
        "local-gpu",
        metrics=RuntimeMetrics(
            gpu_devices=(
                GpuDeviceMetrics(
                    vendor="NVIDIA",
                    model="GTX 1060S",
                    total_vram_bytes=6 * 1024**3,
                    available_vram_bytes=4 * 1024**3,
                    utilization_percent=20,
                ),
            ),
            model_inventory=("qwen2.5-coder:3b",),
            mock=False,
            inference_backend="ollama",
        ),
    )
    scheduler = RuntimeScheduler([no_gpu, gpu])

    selected = scheduler.select(
        RuntimeRequirements(
            model="qwen2.5-coder:3b",
            requires_gpu=True,
            min_vram_bytes=3 * 1024**3,
        )
    )

    assert selected.node_id == "local-gpu"
    assert selected.metrics.gpu_devices[0].model == "GTX 1060S"


def test_scheduler_excludes_mock_remote_nodes_by_default() -> None:
    mock_remote = FakeRuntime(
        "remote-mock",
        runtime_type="remote_gpu",
        metrics=RuntimeMetrics(
            mock=True,
            inference_backend="mock",
            model_inventory=("qwen2.5-coder:3b",),
        ),
    )
    scheduler = RuntimeScheduler([mock_remote])

    with pytest.raises(NoRuntimeAvailableError, match="mock runtime is not allowed"):
        scheduler.select()


def test_scheduler_does_not_invent_unknown_context_capacity() -> None:
    runtime = FakeRuntime(
        "context-unknown",
        metrics=RuntimeMetrics(
            gpu_devices=(GpuDeviceMetrics(vendor="NVIDIA", model="Test GPU"),),
            model_inventory=("qwen2.5-coder:3b",),
            mock=False,
            inference_backend="ollama",
        ),
    )
    scheduler = RuntimeScheduler([runtime])

    with pytest.raises(NoRuntimeAvailableError, match="context capacity is unknown"):
        scheduler.select(RuntimeRequirements(context_tokens=4096))


def test_scheduler_honors_exact_production_runtime_identity() -> None:
    target = FakeRuntime(
        "Node-002",
        runtime_type="remote_gpu",
        endpoint="https://192.168.2.2:8765",
        metrics=RuntimeMetrics(
            gpu_devices=(GpuDeviceMetrics(vendor="NVIDIA", model="RTX A400"),),
            model_inventory=("qwen2.5-coder:3b",),
            mock=False,
            inference_backend="ollama",
        ),
    )
    alternate = FakeRuntime("local-gpu")
    scheduler = RuntimeScheduler([alternate, target])

    selected = scheduler.select(
        RuntimeRequirements(
            model="qwen2.5-coder:3b",
            requires_gpu=True,
            node_id="Node-002",
            runtime_type="remote_gpu",
            inference_backend="ollama",
            gpu_model="RTX A400",
            endpoint="https://192.168.2.2:8765",
        )
    )

    assert selected.node_id == "Node-002"
    assert selected.identity["type"] == "remote_gpu"
    assert selected.metrics.inference_backend == "ollama"


def test_scheduler_blocks_when_required_gpu_model_is_not_reported() -> None:
    runtime = FakeRuntime(
        "Node-002",
        runtime_type="remote_gpu",
        metrics=RuntimeMetrics(
            gpu_devices=(GpuDeviceMetrics(vendor="NVIDIA", model="RTX A100"),),
            model_inventory=("qwen2.5-coder:3b",),
            mock=False,
            inference_backend="ollama",
        ),
    )

    with pytest.raises(NoRuntimeAvailableError, match="required GPU"):
        RuntimeScheduler([runtime]).select(
            RuntimeRequirements(
                model="qwen2.5-coder:3b",
                node_id="Node-002",
                runtime_type="remote_gpu",
                inference_backend="ollama",
                gpu_model="RTX A400",
            )
        )


@pytest.mark.parametrize(
    ("node_id", "runtime_type", "backend", "reason"),
    [
        ("Node-003", "remote_gpu", "ollama", "required node"),
        ("Node-002", "local_gpu", "ollama", "required type"),
        ("Node-002", "remote_gpu", "mock", "required backend"),
    ],
)
def test_scheduler_blocks_runtime_that_does_not_match_exact_identity(
    node_id: str,
    runtime_type: str,
    backend: str,
    reason: str,
) -> None:
    runtime = FakeRuntime(
        node_id,
        runtime_type=runtime_type,
        metrics=RuntimeMetrics(
            gpu_devices=(GpuDeviceMetrics(vendor="NVIDIA", model="RTX A400"),),
            model_inventory=("qwen2.5-coder:3b",),
            mock=False,
            inference_backend="ollama",
        ),
    )
    scheduler = RuntimeScheduler([runtime])

    with pytest.raises(NoRuntimeAvailableError, match=reason):
        scheduler.select(
            RuntimeRequirements(
                model="qwen2.5-coder:3b",
                requires_gpu=True,
                node_id="Node-002",
                runtime_type="remote_gpu",
                inference_backend="ollama" if backend != "mock" else backend,
            )
        )


def test_scheduler_registry_supports_dynamic_registration_and_safe_evidence() -> None:
    scheduler = RuntimeScheduler([])
    runtime = FakeRuntime(
        "new-node",
        metrics=RuntimeMetrics(
            gpu_devices=(GpuDeviceMetrics(vendor="NVIDIA", model="Test GPU"),),
            mock=False,
            inference_backend="ollama",
            model_inventory=("qwen2.5-coder:3b",),
        ),
    )
    assert scheduler.register(runtime) == "new-node"
    selection = scheduler.select()

    assert "token" not in selection.to_evidence()["identity"]
    assert scheduler.unregister("new-node", shutdown=False)
    with pytest.raises(NoRuntimeAvailableError, match="no runtimes are registered"):
        scheduler.select()
