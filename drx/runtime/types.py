"""Runtime types for Function Calling support."""

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class GpuDeviceMetrics:
    vendor: str | None = None
    model: str | None = None
    total_vram_bytes: int | None = None
    available_vram_bytes: int | None = None
    utilization_percent: float | None = None


@dataclass(frozen=True, slots=True)
class RuntimeMetrics:
    health: bool | None = None
    latency_ms: float | None = None
    gpu_devices: tuple[GpuDeviceMetrics, ...] = ()
    model_inventory: tuple[str, ...] = ()
    max_context_tokens: int | None = None
    concurrency_limit: int | None = None
    active_requests: int | None = None
    capabilities: tuple[str, ...] = ()
    mock: bool | None = None
    inference_backend: str | None = None
    source: str | None = None
    context_error_classification: str | None = None
    error_classification: str | None = None
    observed_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["gpu_devices"] = [asdict(device) for device in self.gpu_devices]
        payload["model_inventory"] = list(self.model_inventory)
        payload["capabilities"] = list(self.capabilities)
        return payload


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str

    def parsed_arguments(self) -> dict[str, Any]:
        import json

        if not self.arguments:
            return {}
        try:
            result = json.loads(self.arguments)
        except (json.JSONDecodeError, TypeError):
            return {}
        return result if isinstance(result, dict) else {}


@dataclass(frozen=True, slots=True)
class GenerationResult:
    content: str
    tool_calls: tuple[ToolCall, ...] = field(default_factory=tuple)
    finish_reason: str = "stop"

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)


@dataclass(frozen=True, slots=True)
class ToolSchema:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Message:
    role: str
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = field(default_factory=tuple)
    tool_call_id: str = ""