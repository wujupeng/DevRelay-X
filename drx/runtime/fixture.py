"""Deterministic runtime responses for isolated coding-loop tests."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

from drx.runtime.types import GenerationResult, Message, RuntimeMetrics

FixtureResponse = str | Callable[[str], str]


class FixtureRuntime:
    """A local test runtime that is always explicitly marked as mock."""

    def __init__(
        self,
        responses: list[FixtureResponse] | tuple[FixtureResponse, ...],
        *,
        model_id: str = "fixture-coding-model",
        latency_ms: float = 0,
    ) -> None:
        if not model_id.strip():
            raise ValueError("fixture model ID must not be empty")
        if latency_ms < 0:
            raise ValueError("fixture latency cannot be negative")
        self.model_id = model_id
        self.latency_ms = latency_ms
        self.prompts: list[str] = []
        self._responses = deque(responses)
        self._closed = False
        self._cancelled = False
        self._last_execution_metadata: dict[str, Any] = {
            "runtime_type": "fixture",
            "node_id": "fixture-runtime",
            "model": model_id,
            "transport": "in-process",
            "stream": "fixture",
            "mock": True,
            "inference_backend": "fixture",
            "completion_status": "not_started",
        }

    @property
    def last_execution_metadata(self) -> dict[str, Any]:
        return dict(self._last_execution_metadata)

    def identify(self) -> dict[str, Any]:
        return {
            "type": "fixture",
            "node_id": "fixture-runtime",
            "model": self.model_id,
            "mock": True,
            "backend": "fixture",
            "transport": "in-process",
            "stream": "fixture",
        }

    def capabilities(self) -> list[str]:
        return ["text-generation", "streaming", "deterministic-fixture"]

    def health_check(self) -> bool:
        return not self._closed

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": self.model_id, "mock": True, "backend": "fixture"}]

    def metrics(self) -> RuntimeMetrics:
        return RuntimeMetrics(
            health=self.health_check(),
            latency_ms=self.latency_ms,
            model_inventory=(self.model_id,),
            capabilities=tuple(self.capabilities()),
            mock=True,
            inference_backend="fixture",
            source="fixture-runtime",
        )

    def generate(self, prompt: str) -> str:
        if not self.health_check():
            raise RuntimeError("fixture runtime is shut down")
        if self._cancelled:
            raise RuntimeError("fixture inference was cancelled")
        if not self._responses:
            raise RuntimeError("fixture runtime has no response configured")
        started = time.monotonic()
        self.prompts.append(prompt)
        response = self._responses.popleft()
        output = response(prompt) if callable(response) else response
        if not isinstance(output, str):
            raise TypeError("fixture response must be text")
        self._last_execution_metadata = {
            "runtime_type": "fixture",
            "node_id": "fixture-runtime",
            "model": self.model_id,
            "transport": "in-process",
            "stream": "fixture",
            "mock": True,
            "inference_backend": "fixture",
            "started_at": datetime.now(UTC).isoformat(),
            "ended_at": datetime.now(UTC).isoformat(),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "completion_status": "completed",
        }
        return output

    def stream_generate(
        self,
        prompt: str,
        *,
        timeout_seconds: float | None = None,
    ) -> Iterator[str]:
        del timeout_seconds
        yield self.generate(prompt)

    def stream(self, prompt: str) -> Iterator[str]:
        return self.stream_generate(prompt)

    def cancel(self, request_id: str | None = None) -> bool:
        del request_id
        if self._closed:
            return False
        self._cancelled = True
        self._last_execution_metadata["completion_status"] = "cancelled"
        return True

    def estimate_capability(self, task: str) -> dict[str, Any]:
        return {"runtime_type": "fixture", "task_length": len(task)}

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict[str, Any]] | None = None,
        *,
        history: list[Message] | None = None,
    ) -> GenerationResult:
        if tools or history:
            raise NotImplementedError("fixture runtime does not emulate tools or history")
        return GenerationResult(content=self.generate(prompt))

    def shutdown(self) -> None:
        self._closed = True
