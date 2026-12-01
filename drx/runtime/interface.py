from collections.abc import Iterator
from typing import Any, Protocol

from drx.runtime.types import GenerationResult, Message, RuntimeMetrics


class ModelRuntime(Protocol):
    def identify(self) -> dict[str, Any]: ...

    def capabilities(self) -> list[str]: ...

    def health_check(self) -> bool: ...

    def list_models(self) -> list[dict[str, Any]]: ...

    def metrics(self) -> RuntimeMetrics: ...

    def generate(self, prompt: str) -> str: ...

    def stream_generate(
        self,
        prompt: str,
        *,
        timeout_seconds: float | None = None,
    ) -> Iterator[str]: ...

    def stream(self, prompt: str) -> Iterator[str]: ...

    def cancel(self, request_id: str | None = None) -> bool: ...

    def estimate_capability(self, task: str) -> dict[str, Any]: ...

    def shutdown(self) -> None: ...

    def generate_with_tools(
        self,
        prompt: str,
        tools: list[dict[str, Any]] | None = None,
        *,
        history: list[Message] | None = None,
    ) -> GenerationResult: ...

