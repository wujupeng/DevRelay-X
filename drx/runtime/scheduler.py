"""Capability-aware runtime registry and deterministic runtime selection."""

import math
import time
from dataclasses import dataclass, replace
from threading import RLock
from typing import Any

import httpx

from drx.runtime.interface import ModelRuntime
from drx.runtime.types import RuntimeMetrics


@dataclass(frozen=True, slots=True)
class RuntimeRequirements:
    model: str | None = None
    min_vram_bytes: int = 0
    context_tokens: int = 0
    max_latency_ms: float | None = None
    requires_gpu: bool = False
    allow_mock: bool = False
    priority: int = 0
    node_id: str | None = None
    runtime_type: str | None = None
    inference_backend: str | None = None
    gpu_model: str | None = None
    endpoint: str | None = None

    def __post_init__(self) -> None:
        if self.min_vram_bytes < 0 or self.context_tokens < 0:
            raise ValueError("runtime resource requirements cannot be negative")
        if self.max_latency_ms is not None and self.max_latency_ms <= 0:
            raise ValueError("max_latency_ms must be greater than zero")
        if not -10 <= self.priority <= 10:
            raise ValueError("runtime priority must be between -10 and 10")
        if any(
            value is not None and not value.strip()
            for value in (
                self.node_id,
                self.runtime_type,
                self.inference_backend,
                self.gpu_model,
                self.endpoint,
            )
        ):
            raise ValueError("runtime identity requirements cannot be empty")

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "min_vram_bytes": self.min_vram_bytes,
            "context_tokens": self.context_tokens,
            "max_latency_ms": self.max_latency_ms,
            "requires_gpu": self.requires_gpu,
            "allow_mock": self.allow_mock,
            "priority": self.priority,
            "node_id": self.node_id,
            "runtime_type": self.runtime_type,
            "inference_backend": self.inference_backend,
            "gpu_model": self.gpu_model,
            "endpoint": self.endpoint,
        }


@dataclass(frozen=True, slots=True)
class RuntimeNodeSnapshot:
    node_id: str
    identity: dict[str, Any]
    healthy: bool
    metrics: RuntimeMetrics | None
    models: tuple[str, ...]
    error_classification: str | None = None


@dataclass(frozen=True, slots=True)
class RuntimeSelection:
    node_id: str
    runtime: ModelRuntime
    identity: dict[str, Any]
    metrics: RuntimeMetrics
    score: float
    reason: str
    requirements: RuntimeRequirements

    def to_evidence(self) -> dict[str, Any]:
        safe_identity = {
            key: self.identity.get(key)
            for key in (
                "type",
                "node_id",
                "endpoint",
                "model",
                "mock",
                "backend",
                "transport",
                "stream",
            )
            if key in self.identity
        }
        return {
            "node_id": self.node_id,
            "identity": safe_identity,
            "score": self.score,
            "reason": self.reason,
            "requirements": self.requirements.to_dict(),
            "metrics": self.metrics.to_dict(),
        }


class RuntimeRegistry:
    def __init__(self) -> None:
        self._runtimes: dict[str, ModelRuntime] = {}
        self._lock = RLock()

    def register(self, runtime: ModelRuntime, *, node_id: str | None = None) -> str:
        identity = runtime.identify()
        resolved_id = node_id or identity.get("node_id")
        if not isinstance(resolved_id, str) or not resolved_id.strip():
            resolved_id = f"{identity.get('type', 'runtime')}:{identity.get('endpoint', '')}"
        if not resolved_id or resolved_id.endswith(":"):
            raise ValueError("runtime must expose a node_id or endpoint")
        with self._lock:
            if resolved_id in self._runtimes:
                raise ValueError(f"runtime node is already registered: {resolved_id}")
            self._runtimes[resolved_id] = runtime
        return resolved_id

    def unregister(self, node_id: str, *, shutdown: bool = False) -> bool:
        with self._lock:
            runtime = self._runtimes.pop(node_id, None)
        if runtime is None:
            return False
        if shutdown:
            runtime.shutdown()
        return True

    def get(self, node_id: str) -> ModelRuntime | None:
        with self._lock:
            return self._runtimes.get(node_id)

    def items(self) -> tuple[tuple[str, ModelRuntime], ...]:
        with self._lock:
            return tuple(self._runtimes.items())

    def discover(self) -> tuple[RuntimeNodeSnapshot, ...]:
        snapshots: list[RuntimeNodeSnapshot] = []
        for node_id, runtime in self.items():
            identity: dict[str, Any] = {}
            try:
                identity = runtime.identify()
                started = time.perf_counter()
                healthy = runtime.health_check()
                probe_latency = (time.perf_counter() - started) * 1000
                if not healthy:
                    snapshots.append(
                        RuntimeNodeSnapshot(
                            node_id=node_id,
                            identity=identity,
                            healthy=False,
                            metrics=RuntimeMetrics(
                                health=False,
                                latency_ms=probe_latency,
                                mock=_bool_or_none(identity.get("mock")),
                                inference_backend=_string_or_none(
                                    identity.get("backend")
                                ),
                                error_classification="health_check_failed",
                            ),
                            models=(),
                            error_classification="health_check_failed",
                        )
                    )
                    continue
                metrics = runtime.metrics()
                raw_models = runtime.list_models()
                models = tuple(
                    model_name
                    for item in raw_models
                    if isinstance(item, dict)
                    and (
                        model_name := _string_or_none(
                            item.get("id", item.get("name"))
                        )
                    )
                )
                inventory = metrics.model_inventory or models
                snapshots.append(
                    RuntimeNodeSnapshot(
                        node_id=node_id,
                        identity=identity,
                        healthy=True,
                        metrics=replace(
                            metrics,
                            health=True,
                            latency_ms=(
                                metrics.latency_ms
                                if metrics.latency_ms is not None
                                else probe_latency
                            ),
                            model_inventory=inventory,
                            mock=(
                                metrics.mock
                                if metrics.mock is not None
                                else _bool_or_none(identity.get("mock"))
                            ),
                            inference_backend=(
                                metrics.inference_backend
                                or _string_or_none(identity.get("backend"))
                            ),
                        ),
                        models=models,
                    )
                )
            except (httpx.HTTPError, OSError, RuntimeError, ValueError) as error:
                snapshots.append(
                    RuntimeNodeSnapshot(
                        node_id=node_id,
                        identity=identity,
                        healthy=False,
                        metrics=None,
                        models=(),
                        error_classification=type(error).__name__,
                    )
                )
        return tuple(snapshots)


class NoRuntimeAvailableError(RuntimeError):
    def __init__(self, reasons: tuple[str, ...]) -> None:
        self.reasons = reasons
        details = "; ".join(reasons) if reasons else "no runtimes are registered"
        super().__init__(f"no runtime satisfies the task requirements ({details})")


class RuntimeScheduler:
    def __init__(self, runtimes: tuple[ModelRuntime, ...] | list[ModelRuntime]) -> None:
        self.registry = RuntimeRegistry()
        for runtime in runtimes:
            self.registry.register(runtime)
        self._owned_runtimes = list(runtimes)

    def register(self, runtime: ModelRuntime, *, node_id: str | None = None) -> str:
        resolved_id = self.registry.register(runtime, node_id=node_id)
        self._owned_runtimes.append(runtime)
        return resolved_id

    def unregister(self, node_id: str, *, shutdown: bool = True) -> bool:
        runtime = self.registry.get(node_id)
        removed = self.registry.unregister(node_id, shutdown=shutdown)
        if removed and runtime is not None and runtime in self._owned_runtimes:
            self._owned_runtimes.remove(runtime)
        return removed

    def discover(self) -> tuple[RuntimeNodeSnapshot, ...]:
        return self.registry.discover()

    def select(
        self,
        requirements: RuntimeRequirements | None = None,
        *,
        exclude_node_ids: frozenset[str] = frozenset(),
    ) -> RuntimeSelection:
        requested = requirements or RuntimeRequirements()
        reasons: list[str] = []
        eligible: list[tuple[float, RuntimeNodeSnapshot, ModelRuntime]] = []
        for snapshot in self.discover():
            if snapshot.node_id in exclude_node_ids:
                reasons.append(f"{snapshot.node_id}: excluded")
                continue
            runtime = self.registry.get(snapshot.node_id)
            if runtime is None:
                reasons.append(f"{snapshot.node_id}: unregistered during discovery")
                continue
            rejection = _ineligible_reason(snapshot, requested)
            if rejection is not None:
                reasons.append(f"{snapshot.node_id}: {rejection}")
                continue
            score = _score(snapshot, requested)
            eligible.append((score, snapshot, runtime))
        if not eligible:
            raise NoRuntimeAvailableError(tuple(reasons))
        score, selected, runtime = max(
            eligible,
            key=lambda item: (item[0], item[1].node_id),
        )
        if selected.metrics is None:
            raise NoRuntimeAvailableError(
                (f"{selected.node_id}: resource metrics are unavailable",)
            )
        gpu_summary = (
            "GPU telemetry available"
            if selected.metrics.gpu_devices
            else "GPU telemetry unknown"
        )
        reason = (
            "selected by health, configured model availability, resource headroom, "
            f"and probe latency; {gpu_summary}"
        )
        return RuntimeSelection(
            node_id=selected.node_id,
            runtime=runtime,
            identity=selected.identity,
            metrics=selected.metrics,
            score=score,
            reason=reason,
            requirements=requested,
        )

    def health_check(self) -> bool:
        return any(snapshot.healthy for snapshot in self.discover())

    def shutdown(self) -> None:
        first_error: Exception | None = None
        for runtime in tuple(self._owned_runtimes):
            try:
                runtime.shutdown()
            except Exception as error:
                if first_error is None:
                    first_error = error
        self._owned_runtimes.clear()
        if first_error is not None:
            raise RuntimeError("one or more runtimes failed to shut down") from first_error


def _ineligible_reason(
    snapshot: RuntimeNodeSnapshot,
    requirements: RuntimeRequirements,
) -> str | None:
    if not snapshot.healthy or snapshot.metrics is None:
        return snapshot.error_classification or "unhealthy"
    if requirements.node_id is not None and snapshot.node_id != requirements.node_id:
        return "runtime node does not match the required node"
    if (
        requirements.endpoint is not None
        and snapshot.identity.get("endpoint") != requirements.endpoint
    ):
        return "runtime endpoint does not match the required endpoint"
    if (
        requirements.runtime_type is not None
        and snapshot.identity.get("type") != requirements.runtime_type
    ):
        return "runtime type does not match the required type"
    if (
        requirements.inference_backend is not None
        and (
            snapshot.metrics.inference_backend
            or snapshot.identity.get("backend")
        )
        != requirements.inference_backend
    ):
        return "inference backend does not match the required backend"
    if requirements.gpu_model is not None and not any(
        device.model is not None
        and requirements.gpu_model.casefold() in device.model.casefold()
        for device in snapshot.metrics.gpu_devices
    ):
        return "GPU model does not match the required GPU"
    metrics = snapshot.metrics
    if requirements.model is not None and requirements.model not in snapshot.models:
        return "requested model is unavailable"
    configured_model = _string_or_none(snapshot.identity.get("model"))
    if (
        requirements.model is not None
        and configured_model is not None
        and configured_model != requirements.model
    ):
        return "runtime is configured for a different model"
    if configured_model is not None and configured_model not in snapshot.models:
        return "configured model is unavailable"
    if not requirements.allow_mock:
        if metrics.mock is True:
            return "mock runtime is not allowed"
        if (
            snapshot.identity.get("type") == "remote_gpu"
            and metrics.mock is not False
        ):
            return "remote runtime has not proven mock=false"
    if (
        snapshot.identity.get("type") in {"local_gpu", "remote_gpu"}
        and not metrics.gpu_devices
    ):
        return "GPU telemetry is unavailable"
    if requirements.requires_gpu and not metrics.gpu_devices:
        return "GPU telemetry is unavailable"
    if requirements.min_vram_bytes:
        available = [
            device.available_vram_bytes
            for device in metrics.gpu_devices
            if device.available_vram_bytes is not None
        ]
        if not available or max(available) < requirements.min_vram_bytes:
            return "available VRAM is unknown or below the requirement"
    if requirements.context_tokens:
        if (
            metrics.max_context_tokens is None
            or metrics.max_context_tokens < requirements.context_tokens
        ):
            return "context capacity is unknown or below the requirement"
    if requirements.max_latency_ms is not None:
        if (
            metrics.latency_ms is None
            or metrics.latency_ms > requirements.max_latency_ms
        ):
            return "runtime probe latency exceeds the requirement"
    if (
        metrics.concurrency_limit is not None
        and metrics.active_requests is not None
        and metrics.active_requests >= metrics.concurrency_limit
    ):
        return "runtime is at its concurrency limit"
    return None


def _score(snapshot: RuntimeNodeSnapshot, requirements: RuntimeRequirements) -> float:
    metrics = snapshot.metrics
    if metrics is None:
        return -math.inf
    score = 0.0
    if metrics.gpu_devices:
        score += 10.0
        best_vram = max(
            (
                device.available_vram_bytes or 0
                for device in metrics.gpu_devices
            ),
            default=0,
        )
        score += min(best_vram / (16 * 1024**3), 1.0) * 4.0
        utilization = [
            device.utilization_percent
            for device in metrics.gpu_devices
            if device.utilization_percent is not None
        ]
        if utilization:
            score -= max(utilization) / 100 * 3.0
    if metrics.latency_ms is not None:
        latency_weight = 0.02 if requirements.priority >= 5 else 0.005
        score -= metrics.latency_ms * latency_weight
    if metrics.active_requests is not None and metrics.concurrency_limit:
        score -= metrics.active_requests / metrics.concurrency_limit * 5.0
    return score


def _string_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _bool_or_none(value: object) -> bool | None:
    return value if isinstance(value, bool) else None
